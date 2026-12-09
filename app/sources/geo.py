"""PLZ → Facebook Marketplace city page.

The bundled GeoNames extract maps a German postal code to its coordinates and
place name. Facebook's own city/street search then supplies the numeric city
page id used in ``/marketplace/<page>/search/``. Results are cached for 90 days
because the doc_id behind the lookup is the most likely thing to change.

GeoNames data: https://download.geonames.org/export/zip/ — CC BY 4.0.
"""

from __future__ import annotations

import csv
import gzip
import json
import logging
import math
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db.models import GeoCache, utcnow
from app.db.session import session_scope
from app.sources.base import SourceError
from app.sources.http import Blocked, get_http

log = logging.getLogger(__name__)

CITY_DOC_ID = "5585904654783609"
GRAPHQL_URL = "https://www.facebook.com/api/graphql/"
ALLOWED_HOSTS = ("www.facebook.com", "facebook.com")
MAX_DISTANCE_KM = 50.0
CACHE_TTL = timedelta(days=90)

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "plz_de.csv.gz"

FB_GRAPHQL_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.6",
    "Content-Type": "application/x-www-form-urlencoded",
    "Sec-Fetch-Site": "same-origin",
}

_places: dict[str, "GeoPlace"] | None = None

# Writes are collected in memory while a search run holds SQLite's single write
# lock; flush_geo_cache() persists them once the run is over. SQLite would
# deadlock here otherwise: the run's session cannot commit while it is awaiting
# the source, and a second connection cannot write until that commit.
_pending: dict[str, "CityTarget"] = {}


@dataclass(frozen=True)
class GeoPlace:
    plz: str
    place: str
    lat: float
    lng: float


@dataclass(frozen=True)
class CityTarget:
    page_id: str
    lat: float
    lng: float
    label: str
    place: str
    from_cache: bool = False


@dataclass(frozen=True)
class _CityCandidate:
    page_id: str
    lat: float
    lng: float
    label: str
    subtitle: str = ""


def _load_places() -> dict[str, GeoPlace]:
    global _places
    if _places is not None:
        return _places
    places: dict[str, GeoPlace] = {}
    try:
        with gzip.open(DATA_PATH, "rt", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    plz = str(row["plz"]).strip()
                    place = str(row["place"]).strip()
                    lat = float(row["lat"])
                    lng = float(row["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                if plz and place:
                    places[plz] = GeoPlace(plz=plz, place=place, lat=lat, lng=lng)
    except OSError:  # pragma: no cover - packaged data should be present
        log.exception("GeoNames PLZ extract could not be read: %s", DATA_PATH)
        return {}
    # Do not cache an empty result: an older install may be missing the data
    # file, and a later retry should not be poisoned by that first attempt.
    if places:
        _places = places
    return places


def normalise_plz(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return None
    return digits[:5].zfill(5)


def lookup_plz(value: str | None) -> GeoPlace | None:
    plz = normalise_plz(value)
    if not plz:
        return None
    return _load_places().get(plz)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return radius * 2 * math.asin(math.sqrt(a))


def _is_city(candidate: _CityCandidate) -> bool:
    kind = candidate.subtitle.split(" ·", 1)[0].strip().lower()
    return kind in ("city", "stadt")


def _pick_candidate(
    candidates: list[_CityCandidate], lat: float, lng: float
) -> _CityCandidate | None:
    nearby: list[tuple[float, _CityCandidate]] = []
    for candidate in candidates:
        distance = haversine_km(lat, lng, candidate.lat, candidate.lng)
        if distance <= MAX_DISTANCE_KM:
            nearby.append((distance, candidate))
    if not nearby:
        return None
    nearby.sort(key=lambda item: (not _is_city(item[1]), item[0]))
    return nearby[0][1]


def _parse_city_response(text: str) -> list[_CityCandidate]:
    text = text.strip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);") :]
    payload = json.loads(text)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ValueError("GraphQL response had no data")
    search = data.get("city_street_search") or {}
    results = search.get("street_results") or {}
    candidates: list[_CityCandidate] = []
    for edge in results.get("edges") or []:
        node = (edge or {}).get("node") or {}
        page = node.get("page") or {}
        location = node.get("location") or {}
        page_id = str(page.get("id") or "").strip()
        label = str(node.get("single_line_address") or "").strip()
        try:
            lat = float(location.get("latitude"))
            lng = float(location.get("longitude"))
        except (TypeError, ValueError):
            continue
        if not page_id or not label:
            continue
        candidates.append(
            _CityCandidate(
                page_id=page_id,
                lat=lat,
                lng=lng,
                label=label,
                subtitle=str(node.get("subtitle") or ""),
            )
        )
    return candidates


async def fetch_city_candidates(place: str) -> list[_CityCandidate]:
    variables = json.dumps(
        {
            "params": {
                "caller": "MARKETPLACE",
                # Facebook expects SUBCITY (no underscore); SUB_CITY makes the
                # GraphQL server reject the whole request. POSTAL_CODE is needed
                # for small places that only match via their PLZ.
                "page_category": ["CITY", "SUBCITY", "NEIGHBORHOOD", "POSTAL_CODE"],
                "query": place,
            }
        },
        separators=(",", ":"),
    )
    text = await get_http().post(
        GRAPHQL_URL,
        data={"doc_id": CITY_DOC_ID, "variables": variables},
        allowed_hosts=ALLOWED_HOSTS,
        headers=FB_GRAPHQL_HEADERS,
    )
    assert isinstance(text, str)
    return _parse_city_response(text)


def _cache_key(plz: str) -> str:
    return f"fb-city:{plz}"


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _read_cache(plz: str) -> CityTarget | None:
    key = _cache_key(plz)
    pending = _pending.get(key)
    if pending is not None:
        return replace(pending, from_cache=True)
    with session_scope() as session:
        row = session.get(GeoCache, key)
        if row is None:
            return None
        fetched = _aware(row.fetched_at)
        if fetched and datetime.now(timezone.utc) - fetched > CACHE_TTL:
            return None
        return CityTarget(
            page_id=row.page_id,
            lat=row.lat,
            lng=row.lng,
            label=row.label,
            place=row.label,
            from_cache=True,
        )


def _write_cache(plz: str, target: CityTarget) -> None:
    _pending[_cache_key(plz)] = target


def flush_geo_cache() -> None:
    """Persist cache entries collected during a run. Never raises."""
    if not _pending:
        return
    pending = dict(_pending)
    try:
        with session_scope() as session:
            for key, target in pending.items():
                row = session.get(GeoCache, key)
                if row is None:
                    row = GeoCache(key=key)
                row.page_id = target.page_id
                row.lat = target.lat
                row.lng = target.lng
                row.label = target.label
                row.fetched_at = utcnow()
                session.add(row)
    except Exception:
        log.warning("Could not persist geo cache", exc_info=True)
        return
    # Drop only what was written; a concurrent run may have queued more.
    for key in pending:
        _pending.pop(key, None)


def _slug(place: str) -> str:
    value = place.strip().lower()
    for source, replacement in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        value = value.replace(source, replacement)
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value[:80] or "berlin"


async def _lookup_plz_direct(plz: str) -> CityTarget | None:
    """Ask Facebook's own location search for the postal code.

    This keeps valid PLZs working when the bundled GeoNames extract is missing
    from an older/copied install. Facebook returns the PLZ's place page with
    coordinates, so no local coordinates are required.
    """
    try:
        candidates = await fetch_city_candidates(plz)
    except Blocked:
        raise
    except Exception as exc:
        log.warning("Facebook PLZ-only lookup failed for %s (%s)", plz, exc)
        return None
    if not candidates:
        return None
    matching = [candidate for candidate in candidates if plz in candidate.label]
    pool = matching or candidates
    picked = next((candidate for candidate in pool if _is_city(candidate)), pool[0])
    return CityTarget(
        page_id=picked.page_id,
        lat=picked.lat,
        lng=picked.lng,
        label=picked.label or plz,
        place=picked.label or plz,
    )


async def city_page_for_plz(value: str | None) -> CityTarget:
    """Resolve a PLZ to a Facebook city page id, with cache and slug fallback."""
    plz = normalise_plz(value)
    if not plz:
        raise SourceError("Facebook needs a PLZ")

    cached = _read_cache(plz)
    if cached is not None:
        return cached

    place = lookup_plz(plz)
    if place is None:
        log.warning(
            "PLZ %s is not in the bundled GeoNames extract; asking Facebook directly",
            plz,
        )
        target = await _lookup_plz_direct(plz)
        if target is None:
            raise SourceError(
                f"Facebook: could not resolve German postal code {plz} "
                "(PLZ data missing or unknown)"
            )
        _write_cache(plz, target)
        return target

    target: CityTarget | None = None
    try:
        candidates = await fetch_city_candidates(place.place)
        picked = _pick_candidate(candidates, place.lat, place.lng)
        if picked is None:
            raise ValueError("no city page within 50 km")
        target = CityTarget(
            page_id=picked.page_id,
            lat=picked.lat,
            lng=picked.lng,
            label=picked.label or place.place,
            place=place.place,
        )
    except Blocked:
        # A block must reach the runner so the source pauses; do not hide it
        # behind a fallback slug.
        raise
    except Exception as exc:
        log.warning(
            "Facebook city lookup failed for PLZ %s (%s); using place slug %r",
            plz,
            exc,
            place.place,
        )
        target = CityTarget(
            page_id=_slug(place.place),
            lat=place.lat,
            lng=place.lng,
            label=place.place,
            place=place.place,
        )

    _write_cache(plz, target)
    return target
