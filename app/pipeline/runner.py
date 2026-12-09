"""One search run: fetch → dedupe → filter → details → score → decide → notify.

The same function powers the scheduler and the “Run” button. A dry run executes
the whole pipeline inside a transaction that is rolled back, so it can show what
*would* happen without marking listings as seen or sending alerts.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db.models import (
    Evaluation,
    Listing as ListingRow,
    PendingAlert,
    Search,
    SellerFlag,
    SourceHealth,
)
from app.db.session import get_engine
from app.logdb import flush_pending_logs, log_event, log_exception
from app.pipeline.decide import decide
from app.pipeline.filters import hard_filter
from app.pipeline.normalize import description_hash, product_key
from app.pipeline.query import query_from_search
from app.pipeline.reference_price import PriceContext, record_price, resolve_reference
from app.pipeline.scam_rules import ScamContext, evaluate
from app.runtime import runtime
from app.sources import SOURCE_LABELS, get_source
from app.sources.base import Listing as RawListing
from app.sources.base import SourceError
from app.sources.http import Blocked

log = logging.getLogger(__name__)

MAX_DETAILS_PER_RUN = 12
MAX_PREVIEW_ITEMS = 40


@dataclass
class RunResult:
    search_id: int
    search_name: str = ""
    trigger: str = "schedule"
    found: int = 0
    new: int = 0
    matched: int = 0
    notified: int = 0
    details_fetched: int = 0
    ai_calls: int = 0
    ai_tokens: int = 0
    ai_cost: float = 0.0
    reference_lookups: int = 0
    ai_cache_writes: list = field(default_factory=list)
    reference_memo: dict = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors and not self.blocked

    def summary_line(self) -> str:
        bits = [f"{self.found} found", f"{self.new} new", f"{self.matched} match"]
        if self.dry_run:
            bits.append("dry run — nothing saved")
        else:
            bits.append(f"{self.notified} notified")
        return " · ".join(bits)


@dataclass
class _Candidate:
    source: str
    raw: RawListing


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _health(session: Session, source: str) -> SourceHealth:
    row = session.get(SourceHealth, source)
    if row is None:
        row = SourceHealth(source=source)
        session.add(row)
        # No flush: this runs before a source may write its own cache from a
        # separate connection. The string primary key needs no generated id.
    return row


def _mark_health(
    session: Session,
    source: str,
    *,
    found: int | None = None,
    error: str | None = None,
    blocked_until: datetime | None = None,
) -> tuple[bool, bool]:
    """Update health; return (became_unhealthy, recovered)."""
    row = _health(session, source)
    now = datetime.now(timezone.utc)
    was_failing = (row.consecutive_failures or 0) > 0
    row.last_run_at = now
    if found is not None:
        row.last_found = found
    if error:
        row.last_error = error[:2000]
        row.consecutive_failures = (row.consecutive_failures or 0) + 1
        if blocked_until:
            row.blocked_until = blocked_until
            row.blocked_reason = error[:500]
    else:
        row.last_success_at = now
        row.consecutive_failures = 0
        row.last_error = None
        row.blocked_until = None
        row.blocked_reason = None
    session.add(row)
    return (not was_failing and bool(error)), (was_failing and not error)


async def _health_alert(title: str, body: str) -> None:
    setting = runtime.settings
    if not (setting.telegram_enabled and setting.notify_enabled) or setting.paused:
        return
    tg = runtime.telegram
    if tg is None or not tg.running:
        return
    await tg.send(f"<b>{title}</b>\n{body}")


def _persist(session: Session, raw: RawListing, search_id: int, status: str, reason: str | None) -> ListingRow:
    now = datetime.now(timezone.utc)
    seller = asdict(raw.seller) if raw.seller else {}
    hash_ = description_hash(raw.description)
    key = product_key(raw.title)
    row = ListingRow(
        search_id=search_id,
        source=raw.source,
        external_id=str(raw.external_id),
        url=raw.url,
        title=(raw.title or "")[:400],
        price=raw.price,
        shipping_price=raw.shipping_price,
        currency=raw.currency or "EUR",
        location=raw.location,
        condition=raw.condition,
        description=raw.description,
        description_hash=hash_,
        product_key=key,
        image_url=raw.image_url,
        images=list(raw.images or []),
        seller=seller,
        extra=raw.extra or {},
        posted_at=raw.posted_at,
        first_seen=now,
        last_seen=now,
        status=status,
        reason=reason,
    )
    session.add(row)
    session.flush()
    return row


def _duplicate_description(session: Session, row_hash: str | None, source: str, seller_id: str | None) -> bool:
    if not row_hash:
        return False
    since = datetime.now(timezone.utc) - timedelta(days=45)
    stmt = select(ListingRow.id).where(
        ListingRow.description_hash == row_hash,
        ListingRow.first_seen >= since,
    )
    for other_id in session.exec(stmt).all():
        other = session.get(ListingRow, other_id)
        if other is None:
            continue
        other_seller = str((other.seller or {}).get("id") or "")
        if (other.source, other_seller) != (source, seller_id or ""):
            return True
    return False


async def _send_or_hold(
    session: Session,
    search: Search,
    row: ListingRow,
    evaluation: Evaluation,
    result: RunResult,
) -> bool:
    setting = runtime.settings
    if not setting.telegram_enabled or not setting.telegram_token:
        row.status = "new"
        row.reason = (row.reason or "") + "; Telegram is off"
        return False

    suppressed, why = runtime.notifications_suppressed()
    if suppressed:
        if why in ("quiet", "mute") and setting.quiet_mode == "digest":
            session.add(
                PendingAlert(
                    listing_id=row.id,
                    search_id=search.id,
                    evaluation_id=evaluation.id,
                    hold_reason=why,
                )
            )
            row.status = "new"
            row.reason = (row.reason or "") + f"; held for digest ({why})"
            log_event("INFO", "notify", f"{row.title[:80]} held for digest ({why})", session=session)
        else:
            row.status = "filtered"
            row.reason = (row.reason or "") + f"; dropped ({why})"
        return False

    tg = runtime.telegram
    if tg is None or not tg.running:
        row.status = "new"
        row.reason = (row.reason or "") + "; Telegram bot is not running"
        return False

    try:
        ok = await tg.send_alert(row, evaluation, search)
    except Exception as exc:
        log.warning("Telegram send failed for %s: %s", row.external_id, exc)
        ok = False
    if ok:
        row.status = "notified"
        result.notified += 1
        log_event("INFO", "notify", f"Sent alert: {row.title[:100]}", session=session)
    else:
        row.status = "new"
        row.reason = (row.reason or "") + "; Telegram send failed"
    return ok


async def _evaluate(
    session: Session,
    search: Search,
    candidate: _Candidate,
    blocked_sellers: set[tuple[str, str]],
    result: RunResult,
    *,
    notify: bool,
) -> None:
    raw = candidate.raw
    seller_id = str((raw.seller.id if raw.seller else "") or "")
    seller_flagged = bool(seller_id) and (raw.source, seller_id) in blocked_sellers

    row = _persist(session, raw, search.id, status="new", reason=None)
    result.new += 1

    lookup_text = search.query or raw.title
    if "://" in lookup_text:
        lookup_text = raw.title
    ctx_prices: PriceContext = await resolve_reference(
        session,
        search_text=lookup_text,
        product_key=row.product_key,
        current_price=row.price,
        result=result,
    )
    duplicate = _duplicate_description(session, row.description_hash, raw.source, seller_id or None)

    scam_ctx = ScamContext(
        median_price=ctx_prices.median,
        new_price=ctx_prices.new_price,
        seller_flagged=seller_flagged,
        duplicate_description=duplicate,
        safe_payment=bool(raw.extra.get("buyer_protection")),
        listing_count=raw.extra.get("seller_listing_count"),
        ebay_feedback_percent=raw.extra.get("feedback_percent"),
        ebay_feedback_score=raw.extra.get("feedback_score"),
        ebay_location_country=raw.extra.get("location_country"),
    )
    assessment = evaluate(raw, scam_ctx, weights=runtime.settings.scam_weights or {})

    ai = None
    if (
        search.mode in ("ai", "both")
        and runtime.settings.ai_enabled
        and not assessment.hard
    ):
        try:
            from app.pipeline.ai_judge import judge

            ai = await judge(session, search, raw, ctx_prices, assessment, result)
        except Exception as exc:  # AI failure must not stop the run
            log_exception("ai", "AI judge failed", exc, session=session)
            result.errors.append(f"AI judge failed: {exc}")

    decision = decide(search, raw, assessment, ai)

    row.status = decision.status
    row.reason = decision.reason
    session.add(row)

    evaluation = Evaluation(
        listing_id=row.id,
        search_id=search.id,
        rule_scam_score=assessment.score,
        rule_reasons=assessment.reasons,
        rule_keys=list(assessment.triggered),
        ai_deal_score=ai.deal_score if ai else None,
        ai_scam_risk=ai.scam_risk if ai else None,
        ai_reasoning=ai.reasoning if ai else None,
        ai_model=ai.model if ai else None,
        ai_tokens=ai.tokens if ai else None,
        ai_cost=ai.cost if ai else None,
        reference_price=ctx_prices.reference,
        reference_source=ctx_prices.source,
        median_price=ctx_prices.median,
        decision=decision.category,
        reason=decision.reason,
    )
    session.add(evaluation)
    session.flush()

    result.matched += 1 if decision.notify else 0

    if not decision.notify:
        if decision.status == "scam":
            log_event(
                "WARNING",
                raw.source,
                f"Scam drop ({assessment.score}): {raw.title[:80]} — {'; '.join(assessment.reasons[:3])}",
                session=session,
            )
        else:
            log_event("INFO", raw.source, f"Filtered: {raw.title[:80]} — {decision.reason}", session=session)
    else:
        if notify:
            await _send_or_hold(session, search, row, evaluation, result)
        else:
            log_event("INFO", raw.source, f"Dry run match: {raw.title[:80]} — {decision.reason}", session=session)

    if len(result.items) < MAX_PREVIEW_ITEMS:
        result.items.append(
            {
                "title": row.title,
                "url": row.url,
                "source": row.source,
                "price": row.price,
                "location": row.location,
                "scam": assessment.score,
                "deal": ai.deal_score if ai else None,
                "notify": decision.notify,
                "status": row.status,
                "reason": decision.reason,
                "reasons": assessment.reasons,
                "reference": ctx_prices.reference,
            }
        )

    if not assessment.hard:
        record_price(session, row.product_key, row.price, row.source, condition=row.condition)


async def run_search(search_id: int, *, notify: bool = True, trigger: str = "schedule") -> RunResult:
    started = time.monotonic()
    from app.util import ensure_seller_hash_salt

    # Create the salt before this run takes SQLite's write lock.
    ensure_seller_hash_salt()
    with Session(get_engine(), expire_on_commit=False) as session:
        search = session.get(Search, search_id)
        result = RunResult(search_id=search_id, trigger=trigger, dry_run=not notify)
        if search is None:
            result.errors.append("Search not found")
            return result
        result.search_name = search.name

        # A plain flag is enough: everything runs on one event loop, and unlike
        # asyncio.Lock it cannot outlive the loop it was created in.
        if runtime.run_locks.get(search_id):
            result.errors.append("A run of this search is already in progress")
            return result
        runtime.run_locks[search_id] = True
        try:
            try:
                await _run(session, search, result, notify=notify)
            except Exception as exc:
                log_exception("pipeline", f"Search “{search.name}” crashed", exc, session=session)
                result.errors.append(f"{exc.__class__.__name__}: {exc}")
                session.rollback()
                search = session.get(Search, search_id)
            result.duration_ms = int((time.monotonic() - started) * 1000)
            _finish(session, search, result)
            if notify:
                session.commit()
            else:
                session.rollback()
        finally:
            runtime.run_locks.pop(search_id, None)

    # AI spend and the verdict cache are committed even after a rolled-back
    # dry run: the money was really spent and the cache avoids paying twice.
    from app.pipeline.ai_judge import persist_ai_side_effects

    persist_ai_side_effects(result)

    # Source caches (geo lookup, Apify usage) were queued in memory while the
    # run held SQLite's write lock; write them now that the session is closed.
    # This also applies to a dry run: the lookup really happened.
    from app.sources.facebook_apify import flush_apify_usage
    from app.sources.geo import flush_geo_cache
    from app.util import flush_seller_salt

    flush_geo_cache()
    flush_apify_usage()
    flush_seller_salt()
    flush_pending_logs()
    return result


def _finish(session: Session, search: Search | None, result: RunResult) -> None:
    if search is None:
        return
    search.last_run_at = datetime.now(timezone.utc)
    search.last_run_found = result.found
    search.last_run_new = result.new
    if result.blocked:
        search.last_status = "blocked"
        search.last_error = "; ".join(result.blocked)[:2000]
    elif result.errors:
        search.last_status = "error"
        search.last_error = "; ".join(result.errors)[:2000]
    else:
        search.last_status = "ok"
        search.last_error = None
    session.add(search)


async def _run(session: Session, search: Search, result: RunResult, *, notify: bool) -> None:
    query = query_from_search(search)
    blocked_sellers = {
        (flag.source, flag.seller_id)
        for flag in session.exec(select(SellerFlag).where(SellerFlag.active == True)).all()  # noqa: E712
    }

    candidates: list[_Candidate] = []
    seen: set[tuple[str, str]] = set()
    source_impls = {}
    now = datetime.now(timezone.utc)

    for source_id in search.sources or []:
        if source_id not in SOURCE_LABELS:
            result.errors.append(f"Unknown source {source_id}")
            continue
        health = _health(session, source_id)
        blocked_until = _aware(health.blocked_until)
        if blocked_until and blocked_until > now:
            result.blocked.append(f"{source_id} blocked until {blocked_until:%H:%M} UTC")
            continue
        try:
            source_impl = get_source(source_id)
        except Exception as exc:
            result.errors.append(f"{source_id}: {exc}")
            continue
        source_impls[source_id] = source_impl

        try:
            raws = await asyncio.wait_for(source_impl.search(query), timeout=150)
        except Blocked as exc:
            _mark_health(session, source_id, error=str(exc), blocked_until=exc.until)
            result.blocked.append(f"{source_id}: {exc}")
            log_event("WARNING", source_id, str(exc), session=session)
            continue
        except asyncio.TimeoutError:
            _mark_health(session, source_id, error="search timed out after 150 s")
            result.errors.append(f"{source_id}: timed out")
            continue
        except Exception as exc:
            _mark_health(session, source_id, error=f"{exc.__class__.__name__}: {exc}")
            result.errors.append(f"{source_id}: {exc}")
            log_exception(source_id, "Search failed", exc, session=session)
            continue

        unhealthy, recovered = _mark_health(session, source_id, found=len(raws))
        if unhealthy:  # pragma: no cover - needs telegram
            await _health_alert(
                f"⚠️ {SOURCE_LABELS.get(source_id, source_id)} is failing",
                f"{len(raws)} results, source reported an error. Backing off.",
            )
        elif recovered:  # pragma: no cover - needs telegram
            await _health_alert(
                f"✅ {SOURCE_LABELS.get(source_id, source_id)} is back",
                f"Recovered and returned {len(raws)} listings.",
            )
        result.found += len(raws)
        log_event("INFO", source_id, f"Search “{search.name}”: {len(raws)} listings", session=session)

        for raw in raws:
            key = (raw.source, str(raw.external_id))
            if key in seen:
                continue
            seen.add(key)
            existing = session.exec(
                select(ListingRow).where(
                    ListingRow.source == raw.source,
                    ListingRow.external_id == str(raw.external_id),
                )
            ).first()
            if existing is not None:
                existing.last_seen = now
                session.add(existing)
                continue
            reason = hard_filter(raw, search, blocked_sellers)
            if reason:
                _persist(session, raw, search.id, status="filtered", reason=reason)
                result.new += 1
                log_event("DEBUG", raw.source, f"Filtered early: {raw.title[:70]} — {reason}", session=session)
                continue
            candidates.append(_Candidate(source=source_id, raw=raw))

    # Details only for survivors, cheapest first (the interesting deals), with a
    # per-run budget so one busy search cannot hammer detail pages.
    candidates.sort(key=lambda c: c.raw.price if c.raw.price is not None else 10**9)
    details_budget = MAX_DETAILS_PER_RUN
    evaluated: list[_Candidate] = []
    detail_blocked = False

    for candidate in candidates:
        raw = candidate.raw
        source_impl = source_impls.get(candidate.source)
        needs_details = (
            source_impl is not None
            and not raw.extra.get("details_fetched")
            and candidate.source in ("kleinanzeigen", "ebay", "facebook")
        )
        if needs_details and details_budget > 0 and not detail_blocked:
            try:
                raw = await source_impl.fetch_details(raw)  # type: ignore[union-attr]
                details_budget -= 1
                result.details_fetched += 1
            except Blocked as exc:
                _mark_health(session, candidate.source, error=str(exc), blocked_until=exc.until)
                result.blocked.append(f"{candidate.source}: {exc}")
                detail_blocked = True
                log_event("WARNING", candidate.source, str(exc), session=session)
            except SourceError as exc:
                log_event("WARNING", candidate.source, f"Detail fetch failed: {exc}", session=session)
                raw.extra["details_error"] = str(exc)
            except Exception as exc:
                log_exception(candidate.source, "Detail fetch failed", exc, session=session)

            # Price, description or seller may have changed on the detail page.
            reason = hard_filter(raw, search, blocked_sellers)
            if reason:
                _persist(session, raw, search.id, status="filtered", reason=reason)
                result.new += 1
                log_event("DEBUG", candidate.source, f"Filtered after details: {raw.title[:70]} — {reason}", session=session)
                continue

        evaluated.append(_Candidate(source=candidate.source, raw=raw))

    for candidate in evaluated:
        try:
            await _evaluate(session, search, candidate, blocked_sellers, result, notify=notify)
        except Exception as exc:
            log_exception(candidate.source, "Evaluation failed", exc, session=session)
            result.errors.append(f"{candidate.source}: eval failed for {candidate.raw.external_id}")

