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


MODEL_MODIFIERS = {"ti", "super", "xt", "xtx", "x3d", "ultra", "pro", "max", "plus"}


def _has_digit(token: str) -> bool:
    return any(ch.isdigit() for ch in token)


def matches_product(title: str, query: str) -> bool:
    """Does a product title plausibly describe the searched model?

    Used for external reference prices, where relevance matters more than
    recall: “RTX 4070” must not be priced from “RTX 4070 Ti Super” listings, and
    accessories such as a water block should not set the reference either.
    """
    title_tokens = tokens(title)
    query_tokens = tokens(query)
    if not title_tokens or not query_tokens:
        return False

    model_tokens = [t for t in query_tokens if _has_digit(t)]
    for index, model in enumerate(model_tokens):
        position = None
        for i, token in enumerate(title_tokens):
            if token == model:
                position = i
                break
            if token.startswith(model) and token[len(model):] in MODEL_MODIFIERS:
                position = i
                break
        if position is None:
            return False

        query_modifiers: list[str] = []
        for token in query_tokens[query_tokens.index(model) + 1:][:2]:
            if token in MODEL_MODIFIERS:
                query_modifiers.append(token)
        title_modifiers = [t for t in title_tokens[position + 1:position + 3] if t in MODEL_MODIFIERS]
        if set(query_modifiers) - set(title_modifiers):
            return False
        if set(title_modifiers) - set(query_modifiers):
            return False

    words = [t for t in query_tokens if t not in model_tokens and len(t) > 1]
    if words:
        hits = sum(1 for word in words if word in title_tokens)
        if hits < max(1, len(words) // 2):
            return False
    return True


def listing_matches_query(title: str | None, query: str | None) -> bool:
    """Does a listing title plausibly match the searched product?

    Facebook's Marketplace search is fuzzy (``exact=false``), so an "RTX 3090"
    search returns RTX 4060/5060/5080 machines too. This is the local relevance
    gate for those results: every model number from the query must appear in
    the title, and plain words must mostly appear. Stronger variants pass
    ("3090" accepts "3090 Ti"), but a searched "Ti"/"Super" must be present.
    """
    title_tokens = tokens(title)
    query_tokens = [t for t in tokens(query) if len(t) > 1 and t not in NOISE]
    if not title_tokens or not query_tokens:
        return True

    models = [t for t in query_tokens if _has_digit(t)]
    for model in models:
        position = None
        for index, token in enumerate(title_tokens):
            if re.search(rf"(?<!\d){re.escape(model)}(?!\d)", token):
                position = index
                break
        if position is None:
            return False

        matched = title_tokens[position]
        title_modifiers: list[str] = []
        suffix = matched[matched.find(model) + len(model):] if model in matched else ""
        if suffix in MODEL_MODIFIERS:
            title_modifiers.append(suffix)
        title_modifiers.extend(
            token for token in title_tokens[position + 1:position + 3]
            if token in MODEL_MODIFIERS
        )
        query_index = query_tokens.index(model)
        query_modifiers = [
            token for token in query_tokens[query_index + 1:query_index + 3]
            if token in MODEL_MODIFIERS
        ]
        if set(query_modifiers) - set(title_modifiers):
            return False

    words = [t for t in query_tokens if not _has_digit(t)]
    if words:
        hits = sum(
            1 for word in words
            if any(re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", token) for token in title_tokens)
        )
        if hits < max(1, len(words) // 2):
            return False
    return True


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
