"""Placeholder source; implemented in milestone 5."""

from app.sources.base import Source, SourceError


class GenericShopSource(Source):
    name = "shop_generic"
    label = "Shop product URL"

    async def search(self, query):
        raise SourceError("This source arrives in milestone 5.")
