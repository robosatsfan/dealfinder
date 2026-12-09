"""AI judge: one strict-JSON call per new candidate, cached and budget-capped.

Works with any OpenAI-compatible endpoint (OpenAI, OpenRouter, Ollama, …).
Failures never break a run: the decision falls back to price + rules, exactly
as the plan asks.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict

from sqlmodel import Session, select

from app.db.models import AiCache, AiUsage, Search, Setting, utcnow
from app.logdb import log_event
from app.pipeline.decide import AiVerdict
from app.pipeline.normalize import fold
from app.pipeline.reference_price import PriceContext
from app.pipeline.scam_rules import ScamAssessment
from app.sources.base import Listing
from app.util import now_local

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Du bist ein erfahrener, vorsichtiger Analyst für deutsche Gebrauchtmärkte. "
    "Du bekommst eine gespeicherte Suche und genau eine Anzeige. Entscheide, ob "
    "die Anzeige zum gesuchten Produkt passt (kein Zubehör, kein anderes Modell), "
    "ob der Preis gut ist und ob sie nach Betrug aussieht. Sei skeptisch bei "
    "Preisen weit unter Marktniveau, frischen Konten und ungeschützten "
    "Zahlungswegen. Antworte ausschließlich mit einem JSON-Objekt, ohne Markdown."
)

OUTPUT_SCHEMA = {
    "matches_request": "boolean — is this the product the buyer wants (not a part/accessory/other model)?",
    "product_identified": "string — what the listing actually is, max 8 words",
    "deal_score": "integer 0-100 — value for money vs. the reference prices and condition",
    "scam_risk": "integer 0-100 — likelihood of fraud",
    "fair_price_estimate": "number or null — fair used price in EUR",
    "reasoning": "string — one short German sentence, max 20 words",
}

_missing_config_logged = False


def is_configured(setting: Setting) -> bool:
    return bool(setting.ai_enabled and setting.ai_api_key and setting.ai_model)


def _listing_payload(listing: Listing) -> dict:
    seller = listing.seller
    return {
        "source": listing.source,
        "title": listing.title[:300],
        "price": listing.price,
        "shipping": listing.shipping_price,
        "total": listing.total_price,
        "condition": listing.condition,
        "location": listing.location,
        "description": (listing.description or "")[:1800],
        "images": len(listing.images or []),
        "seller": {
            "name": (seller.name if seller else None),
            "since": (seller.since if seller else None),
            "private": (seller.is_private if seller else None),
            "ratings": (seller.rating_count if seller else None),
            "feedback_percent": listing.extra.get("feedback_percent"),
        },
    }


def build_messages(
    search: Search,
    listing: Listing,
    prices: PriceContext,
    assessment: ScamAssessment,
) -> list[dict]:
    request = {
        "query": search.query,
        "hint": search.ai_hint,
        "min_price": search.min_price,
        "max_price": search.max_price,
        "condition": search.condition,
        "mode": search.mode,
    }
    reference = {
        "new_price": prices.new_price,
        "new_price_source": prices.source,
        "used_median": prices.median,
    }
    user = {
        "request": request,
        "listing": _listing_payload(listing),
        "reference": reference,
        "heuristic_findings": assessment.reasons,
        "output_schema": OUTPUT_SCHEMA,
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "Bewerte diese Anzeige. Antworte nur mit JSON nach diesem Schema:\n"
            + json.dumps(user, ensure_ascii=False, default=str),
        },
    ]


def cache_key_for(search: Search, listing: Listing, model: str) -> str:
    raw = "|".join(
        [
            listing.source,
            str(listing.external_id),
            fold(search.query),
            fold(search.ai_hint),
            str(search.min_price),
            str(search.max_price),
            model,
        ]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _clamp(value, low: int = 0, high: int = 100) -> int | None:
    try:
        return max(low, min(high, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def parse_verdict(content: str) -> AiVerdict | None:
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        payload = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None

    deal = _clamp(payload.get("deal_score"))
    scam = _clamp(payload.get("scam_risk"))
    if deal is None or scam is None:
        return None

    matches = payload.get("matches_request")
    if not isinstance(matches, bool):
        matches = None
    fair = payload.get("fair_price_estimate")
    try:
        fair = round(float(fair), 2) if fair is not None else None
    except (TypeError, ValueError):
        fair = None
    reasoning = payload.get("reasoning")
    reasoning = str(reasoning)[:400] if reasoning else None
    product = payload.get("product_identified")
    product = str(product)[:200] if product else None

    return AiVerdict(
        matches_request=matches,
        deal_score=deal,
        scam_risk=scam,
        fair_price=fair,
        reasoning=reasoning,
        product_identified=product,
    )


# --------------------------------------------------------------------------
# OpenAI-compatible call
# --------------------------------------------------------------------------

def _default_headers() -> dict[str, str]:
    """Identify the client and provide a stable session.

    OpenCode Go asks API clients for their own user agent and an
    `x-opencode-session` header so requests route consistently and prompt
    caching works. Other OpenAI-compatible providers ignore both.
    """
    from app import __version__

    return {
        "User-Agent": f"DealFinder/{__version__}",
        "x-opencode-session": "ses_dealfinder",
    }


def _client(setting: Setting):
    from openai import AsyncOpenAI

    kwargs = {
        "api_key": setting.ai_api_key,
        "timeout": 30,
        "max_retries": 1,
        "default_headers": _default_headers(),
    }
    if setting.ai_base_url:
        kwargs["base_url"] = setting.ai_base_url
    return AsyncOpenAI(**kwargs)


async def _complete(setting: Setting, messages: list[dict]) -> tuple[str, int, int]:
    """Return (content, prompt_tokens, completion_tokens)."""
    client = _client(setting)
    kwargs = {
        "model": setting.ai_model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 500,
        "response_format": {"type": "json_object"},
    }
    try:
        response = await client.chat.completions.create(**kwargs)
    except Exception as exc:
        # Some compatible endpoints reject response_format; retry without it.
        if "response_format" not in str(exc).lower() and "json_object" not in str(exc).lower():
            raise
        kwargs.pop("response_format", None)
        response = await client.chat.completions.create(**kwargs)

    content = (response.choices[0].message.content or "") if response.choices else ""
    usage = response.usage
    return (
        content,
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
    )


def _cost(setting: Setting, prompt_tokens: int, completion_tokens: int) -> float:
    return round(
        prompt_tokens / 1_000_000 * setting.ai_input_usd_per_mtok
        + completion_tokens / 1_000_000 * setting.ai_output_usd_per_mtok,
        6,
    )


def _budget_left(session: Session, result) -> tuple[bool, str]:
    from app.runtime import runtime

    setting = runtime.settings
    day = now_local().strftime("%Y-%m-%d")
    usage = session.exec(select(AiUsage).where(AiUsage.day == day)).first()
    calls = (usage.calls if usage else 0) + getattr(result, "ai_calls", 0)
    cost = (usage.cost if usage else 0.0) + getattr(result, "ai_cost", 0.0)
    if setting.ai_max_calls_per_day and calls >= setting.ai_max_calls_per_day:
        return False, f"daily call cap reached ({calls}/{setting.ai_max_calls_per_day})"
    if setting.ai_daily_budget > 0 and cost >= setting.ai_daily_budget:
        return False, f"daily budget reached (${cost:.2f}/${setting.ai_daily_budget:.2f})"
    return True, ""


async def judge(
    session: Session,
    search: Search,
    listing: Listing,
    prices: PriceContext,
    assessment: ScamAssessment,
    result,
) -> AiVerdict | None:
    global _missing_config_logged
    from app.runtime import runtime

    setting = runtime.settings
    if not is_configured(setting):
        if not _missing_config_logged:
            log.info("AI judge enabled but endpoint/key/model incomplete; falling back")
            _missing_config_logged = True
        return None

    key = cache_key_for(search, listing, setting.ai_model)
    cached = session.exec(select(AiCache).where(AiCache.cache_key == key)).first()
    if cached is not None:
        try:
            verdict = AiVerdict(**cached.payload)
            verdict.cached = True
            verdict.model = cached.model
            return verdict
        except TypeError:
            pass

    allowed, reason = _budget_left(session, result)
    if not allowed:
        log_event("INFO", "ai", f"Skipping AI call: {reason}", session=session)
        return None

    messages = build_messages(search, listing, prices, assessment)
    try:
        content, prompt_tokens, completion_tokens = await _complete(setting, messages)
    except Exception as exc:
        log_event(
            "WARNING",
            "ai",
            f"AI call failed ({exc.__class__.__name__}: {str(exc)[:200]}); using rule fallback",
            session=session,
        )
        return None

    verdict = parse_verdict(content)
    if verdict is None:
        log_event("WARNING", "ai", f"AI returned non-JSON or incomplete output: {content[:200]!r}", session=session)
        return None

    verdict.model = setting.ai_model
    verdict.tokens = prompt_tokens + completion_tokens
    verdict.cost = _cost(setting, prompt_tokens, completion_tokens)

    result.ai_calls += 1
    result.ai_tokens += verdict.tokens
    result.ai_cost += verdict.cost
    result.ai_cache_writes.append((key, setting.ai_model, asdict(verdict)))
    return verdict


async def test_connection(setting: Setting) -> tuple[bool, str]:
    if not (setting.ai_api_key and setting.ai_model):
        return False, "Save an API key and a model first."
    try:
        content, prompt_tokens, completion_tokens = await _complete(
            setting,
            [
                {"role": "system", "content": "Reply with a JSON object only."},
                {"role": "user", "content": 'Return {"ok": true} and nothing else.'},
            ],
        )
    except Exception as exc:
        return False, f"{exc.__class__.__name__}: {str(exc)[:250]}"
    if parse_verdict(content) is not None:
        return True, f"Model {setting.ai_model} answered correctly ({prompt_tokens + completion_tokens} tokens)."
    try:
        payload = json.loads(content)
        if isinstance(payload, dict):
            return True, f"Model {setting.ai_model} answered ({prompt_tokens + completion_tokens} tokens)."
    except ValueError:
        pass
    return False, f"Model answered, but not with JSON: {content[:120]!r}"


# --------------------------------------------------------------------------
# side effects after the run transaction
# --------------------------------------------------------------------------

def persist_ai_side_effects(result) -> None:
    """Write AI spend and cache rows even when a dry run was rolled back.

    Real tokens were spent, and the cache should stop the next dry run from
    paying for the same listing again.
    """
    from app.db.session import get_engine

    writes = getattr(result, "ai_cache_writes", None) or []
    calls = getattr(result, "ai_calls", 0)
    tokens = getattr(result, "ai_tokens", 0)
    cost = getattr(result, "ai_cost", 0.0)
    if not (writes or calls or tokens or cost):
        return
    try:
        with Session(get_engine(), expire_on_commit=False) as session:
            if calls or tokens or cost:
                day = now_local().strftime("%Y-%m-%d")
                row = session.exec(select(AiUsage).where(AiUsage.day == day)).first()
                if row is None:
                    row = AiUsage(day=day)
                row.calls = (row.calls or 0) + calls
                row.tokens = (row.tokens or 0) + tokens
                row.cost = round((row.cost or 0.0) + cost, 6)
                session.add(row)
            for key, model, payload in writes:
                existing = session.exec(select(AiCache).where(AiCache.cache_key == key)).first()
                if existing is None:
                    session.add(AiCache(cache_key=key, model=model, payload=payload))
                else:
                    existing.payload = payload
                    existing.model = model
                    existing.created_at = utcnow()
                    session.add(existing)
            session.commit()
    except Exception:
        log.exception("Could not persist AI side effects")
