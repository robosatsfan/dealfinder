"""Placeholder source; implemented in milestone 5."""

from app.sources.base import Source, SourceError


class GeizhalsSource(Source):
    name = "geizhals"
    label = "Geizhals.de"

    async def search(self, query):
        raise SourceError("This source arrives in milestone 5.")
