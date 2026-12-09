"""Cheap, deterministic filters applied before detail pages cost anything."""

from __future__ import annotations

import re

from app.db.models import Search
from app.pipeline.normalize import fold, keyword_present, listing_matches_query, searchable_text
from app.sources.base import Listing

WANTED_RE = re.compile(r"^(suche|gesucht|gesuche|wtb|looking for)\b")
WANTED_IN_DESCRIPTION_RE = re.compile(r"^(ich\s+suche|suche\s|gesucht\s*:|wtb\b)")


def is_wanted_ad(listing: Listing) -> bool:
    """Kleinanzeigen is full of “Suche RTX 4070” ads priced at 1 €.

    They are people looking to *buy*, not deals, and they pollute every search.
    """
    title = fold(listing.title)
    if WANTED_RE.search(title):
        return True
    description = fold((listing.description or "")[:120])
    return bool(description and WANTED_IN_DESCRIPTION_RE.search(description))


def hard_filter(
    listing: Listing,
    search: Search,
    blocked_sellers: set[tuple[str, str]] | None = None,
) -> str | None:
    """Return a human-readable drop reason, or None if the listing may pass."""
    if is_wanted_ad(listing):
        return "wanted ad, not an offer"

    text = searchable_text(listing)

    if search.exclude_list:
        hit = keyword_present(text, search.exclude_list)
        if hit:
            return f"excluded keyword “{hit}”"

    if search.include_list:
        if not keyword_present(text, search.include_list):
            return "missing required keyword"

    if (
        listing.source == "facebook"
        and search.query
        and "://" not in search.query
        and not listing_matches_query(listing.title, search.query)
    ):
        return f"not matching “{search.query}”"

    if search.max_price is not None:
        if listing.price is None:
            return "no price shown"
        if listing.price > search.max_price:
            return f"price {listing.price:.0f} € above limit"
    if search.min_price is not None and listing.price is not None:
        if listing.price < search.min_price:
            return f"price {listing.price:.0f} € below minimum"

    if search.condition in ("new", "used") and listing.condition:
        if listing.condition != search.condition:
            return f"condition is {listing.condition}"

    shipping = bool(listing.extra.get("shipping_available")) or bool(listing.shipping_price)
    pickup = bool(listing.extra.get("pickup_only"))
    if not search.shipping_ok and not search.pickup_ok:
        return "shipping and pickup both disabled"
    if not search.shipping_ok and shipping and not pickup:
        return "shipping only, shipping disabled"
    if not search.pickup_ok and pickup and not shipping:
        return "pickup only, pickup disabled"

    seller_id = str((listing.seller.id if listing.seller else "") or "")
    if blocked_sellers and seller_id and (listing.source, seller_id) in blocked_sellers:
        return "seller is blocked"

    return None
