"""Geizhals source.

Geizhals (and idealo) currently answer scripted clients with a Cloudflare
challenge ("Sichere Verbindung wird überprüft"), so there is no HTML we can
parse without a headless browser — which the Pi profile explicitly rules out.
Reference prices come from eBay/Amazon/medians instead; see
app/pipeline/reference_price.py.
"""

from app.sources.base import Source, SourceError


class GeizhalsSource(Source):
    name = "geizhals"
    label = "Geizhals.de"

    async def search(self, query):
        raise SourceError(
            "Geizhals is behind a Cloudflare challenge; the reference chain (eBay → Amazon → medians) is used instead."
        )
