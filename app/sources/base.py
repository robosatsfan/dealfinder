"""Source interface.

A source turns a `SearchQuery` into `Listing` objects. Detail pages are fetched
only when the cheap filters pass, so the polite client is not hammered.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar


@dataclass
class SearchQuery:
    query: str = ""
    min_price: float | None = None
    max_price: float | None = None
    plz: str | None = None
    radius_km: int | None = None
    condition: str = "any"  # new | used | any
    shipping_ok: bool = True
    pickup_ok: bool = True
    include_keywords: list[str] = field(default_factory=list)
    exclude_keywords: list[str] = field(default_factory=list)
    limit: int = 40


@dataclass
class Seller:
    id: str | None = None
    name: str | None = None
    since: str | None = None  # ISO date the account was created
    rating_count: int | None = None
    rating_avg: float | None = None
    is_private: bool | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Listing:
    source: str
    external_id: str
    url: str
    title: str
    price: float | None = None
    shipping_price: float | None = None
    currency: str = "EUR"
    location: str | None = None
    condition: str | None = None
    description: str | None = None
    image_url: str | None = None
    images: list[str] = field(default_factory=list)
    seller: Seller | None = None
    posted_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def total_price(self) -> float | None:
        if self.price is None:
            return None
        return round(self.price + (self.shipping_price or 0), 2)


class SourceError(RuntimeError):
    """A source failed; message is user-facing (shown in the UI/logs)."""


class SourceBlocked(SourceError):
    """403/429: back off instead of retrying."""


class Source(ABC):
    name: ClassVar[str] = ""
    label: ClassVar[str] = ""

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[Listing]:
        """Return listings for one search page."""

    async def fetch_details(self, listing: Listing) -> Listing:
        """Enrich a listing (seller, description, shipping). Default: no-op."""
        return listing
