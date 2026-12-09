"""Source registry. Imports are lazy so a broken optional source cannot stop the app."""

from __future__ import annotations

from app.sources.base import Listing, SearchQuery, Seller, Source  # noqa: F401

KNOWN_SOURCES: list[tuple[str, str]] = [
    ("kleinanzeigen", "Kleinanzeigen.de"),
    ("ebay", "eBay.de (API)"),
    ("mydealz", "mydealz.de"),
    ("facebook", "Facebook Marketplace"),
    ("geizhals", "Geizhals.de"),
    ("shop", "Shop product URL"),
]

SOURCE_LABELS = dict(KNOWN_SOURCES)
SOURCE_IDS = [s for s, _ in KNOWN_SOURCES]


def get_source(source_id: str) -> Source:
    if source_id == "kleinanzeigen":
        from app.sources.kleinanzeigen import KleinanzeigenSource

        return KleinanzeigenSource()
    if source_id == "ebay":
        from app.sources.ebay import EbaySource

        return EbaySource()
    if source_id == "mydealz":
        from app.sources.mydealz import MydealzSource

        return MydealzSource()
    if source_id == "facebook":
        from app.sources.facebook import FacebookSource

        return FacebookSource()
    if source_id == "geizhals":
        from app.sources.geizhals import GeizhalsSource

        return GeizhalsSource()
    if source_id == "shop":
        from app.sources.shop_generic import GenericShopSource

        return GenericShopSource()
    raise ValueError(f"unknown source {source_id!r}")
