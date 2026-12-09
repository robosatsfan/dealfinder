"""Normalisation: text folding, product keys, description hashes."""

from __future__ import annotations

import hashlib
import re
import unicodedata

from app.sources.base import Listing

# Words that carry no product identity; dropping them makes the rolling median
# and the duplicate-description check useful instead of noise.
NOISE = {
    "neu", "neuwertig", "neuwertige", "gebraucht", "gebrauchte", "defekt", "defekte",
    "original", "originalverpackt", "ovp", "ungeoeffnet", "ungeöffnet", "verpackt",
    "top", "sehr", "gut", "guter", "wie", "fast", "inkl", "inklusive", "mit",
    "ohne", "und", "oder", "der", "die", "das", "ein", "eine", "einer", "für", "fur",
    "zum", "zur", "von", "vom", "im", "in", "am", "an", "auf", "aus", "bei",
    "vb", "festpreis", "preis", "angebot", "verkauf", "verkaufe", "abzugeben",
    "versand", "versandt", "abholung", "nur", "auch", "sehr", "echt", "wie",
    "rechnung", "garantie", "karton", "zubehoer", "zubehör", "ovp",
    "bundle", "set", "paket", "stueck", "stück", "x", "mal", "bitte", "dringend",
}


def fold(text: str | None) -> str:
    """Lowercase, umlauts transliterated, punctuation collapsed to spaces."""
    if not text:
        return ""
    value = text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def tokens(text: str | None) -> list[str]:
    return [t for t in fold(text).split() if t]


def product_key(title: str | None) -> str | None:
    """A coarse grouping key for the rolling price median.

    Keeps the significant tokens in order, so "RTX 4070" listings group with
    cards of the same model even across sellers. Not a catalogue match by
    design — the plan asks for a rolling median, not exact SKU matching.
    """
    significant = [t for t in tokens(title) if t not in NOISE and len(t) > 1]
    if len(significant) < 2:
        return None
    key = " ".join(significant[:6])
    return key[:120]


def clean_description(text: str | None) -> str | None:
    if not text:
        return None
    value = re.sub(r"https?://\S+", " ", text)
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def description_hash(text: str | None) -> str | None:
    """Stable hash of the description text, used to spot copy-pasted ads.

    Short teasers are ignored: "Ich verkaufe hier…" says nothing and would flag
    half the marketplace.
    """
    cleaned = clean_description(text)
    if not cleaned:
        return None
    folded = fold(cleaned)
    if len(folded) < 120:
        return None
    return hashlib.sha1(folded.encode("utf-8")).hexdigest()


def searchable_text(listing: Listing) -> str:
    parts = [listing.title or "", listing.description or "", listing.extra.get("card_text") or ""]
    return fold(" ".join(parts))


def keyword_present(text: str, keywords: list[str]) -> str | None:
    """Return the first keyword found in already-folded text."""
    for keyword in keywords:
        needle = fold(keyword)
        if not needle:
            continue
        if len(needle) <= 3:
            if re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text):
                return keyword
        elif needle in text:
            return keyword
    return None
