"""Turn a saved Search row into the source-facing SearchQuery."""

from __future__ import annotations

from app.db.models import Search
from app.sources.base import SearchQuery


def query_from_search(search: Search, limit: int = 40) -> SearchQuery:
    return SearchQuery(
        query=search.query,
        min_price=search.min_price,
        max_price=search.max_price,
        plz=search.plz,
        radius_km=search.radius_km,
        condition=search.condition,
        shipping_ok=search.shipping_ok,
        pickup_ok=search.pickup_ok,
        include_keywords=search.include_list,
        exclude_keywords=search.exclude_list,
        limit=limit,
    )
