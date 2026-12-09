"""Polite HTTP client shared by all scrapers.

Rules, from the plan:
  * at least a second between two requests to the same host, plus jitter
  * 403/429 -> exponential backoff and a hard “blocked until” for that host
  * never hammer: one retry for 5xx, none for blocks
  * stay on the expected host, cap the body size

The client is a process-wide singleton so keep-alive connections are reused on
the Pi, where TLS handshakes are expensive.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
)
MAX_BODY = 4_000_000
BLOCK_BASE = timedelta(minutes=20)
BLOCK_MAX = timedelta(hours=6)


@dataclass
class Blocked(Exception):
    message: str
    until: datetime
    status: int = 0

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


@dataclass
class FetchError(Exception):
    message: str
    status: int = 0

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


@dataclass
class _HostState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_request: float = 0.0
    blocked_until: datetime | None = None
    block_streak: int = 0


class PoliteClient:
    def __init__(
        self,
        user_agent: str = USER_AGENT,
        min_gap: float = 1.5,
        timeout: float = 25.0,
    ) -> None:
        self.user_agent = user_agent
        self.min_gap = min_gap
        self._hosts: dict[str, _HostState] = {}
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.6",
                "Cache-Control": "no-cache",
            },
            timeout=timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )

    def _state(self, host: str) -> _HostState:
        if host not in self._hosts:
            self._hosts[host] = _HostState()
        return self._hosts[host]

    def blocked_until(self, host: str) -> datetime | None:
        return self._state(host).blocked_until

    async def _request(
        self,
        method: str,
        url: str,
        *,
        allowed_hosts: tuple[str, ...] = (),
        headers: dict[str, str] | None = None,
        expect: str = "",
        data: dict[str, str] | None = None,
    ) -> httpx.Response:
        host = urlparse(url).hostname or ""
        if not host:
            raise FetchError("Invalid URL")
        state = self._state(host)

        now = datetime.now(timezone.utc)
        if state.blocked_until and state.blocked_until > now:
            remaining = int((state.blocked_until - now).total_seconds() // 60) + 1
            raise Blocked(
                f"{host} is rate-limiting us; retrying in ~{remaining} min",
                state.blocked_until,
                429,
            )

        async with state.lock:
            gap = self.min_gap + random.uniform(0.2, 1.2)
            wait = state.last_request + gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                response = await self._client.request(method, url, headers=headers, data=data)
            except httpx.HTTPError as exc:
                state.last_request = time.monotonic()
                # One retry for transient transport errors.
                log.info("HTTP error for %s (%s); retrying once", url, exc)
                await asyncio.sleep(5)
                try:
                    response = await self._client.request(method, url, headers=headers, data=data)
                except httpx.HTTPError as exc2:
                    state.last_request = time.monotonic()
                    raise FetchError(f"Network error: {exc2.__class__.__name__}") from exc2
            state.last_request = time.monotonic()

        final_host = urlparse(str(response.url)).hostname or ""
        if allowed_hosts and final_host not in allowed_hosts:
            raise FetchError(f"Redirected off-site to {final_host}")

        if response.status_code in (403, 429):
            until = self._register_block(state)
            raise Blocked(
                f"HTTP {response.status_code}: server blocked the request; pausing until "
                f"{until.astimezone(timezone.utc):%H:%M} UTC",
                until,
                response.status_code,
            )
        if response.status_code >= 500:
            raise FetchError(f"HTTP {response.status_code} from {final_host}", response.status_code)
        if response.status_code == 404:
            raise FetchError("HTTP 404: page not found", 404)
        if response.status_code != 200:
            raise FetchError(f"HTTP {response.status_code} from {final_host}", response.status_code)

        if len(response.content) > MAX_BODY:
            raise FetchError("Response too large")

        if expect and expect not in (response.headers.get("content-type") or ""):
            raise FetchError(f"Unexpected content type: {response.headers.get('content-type')}")

        state.block_streak = 0
        return response

    async def get(
        self,
        url: str,
        *,
        allowed_hosts: tuple[str, ...] = (),
        headers: dict[str, str] | None = None,
        expect: str = "",
        return_url: bool = False,
    ) -> str | tuple[str, str]:
        response = await self._request(
            "GET", url, allowed_hosts=allowed_hosts, headers=headers, expect=expect
        )
        if return_url:
            return response.text, str(response.url)
        return response.text

    async def post(
        self,
        url: str,
        *,
        data: dict[str, str] | None = None,
        allowed_hosts: tuple[str, ...] = (),
        headers: dict[str, str] | None = None,
        expect: str = "",
        return_url: bool = False,
    ) -> str | tuple[str, str]:
        """POST with the same per-host gap, retry and block behaviour as GET."""
        response = await self._request(
            "POST", url, allowed_hosts=allowed_hosts, headers=headers, expect=expect, data=data
        )
        if return_url:
            return response.text, str(response.url)
        return response.text

    def _register_block(self, state: _HostState) -> datetime:
        state.block_streak += 1
        delay = min(BLOCK_MAX, BLOCK_BASE * (2 ** (state.block_streak - 1)))
        # A little jitter so a restart does not hit at exactly the same moment.
        delay += timedelta(seconds=random.randint(0, 300))
        state.blocked_until = datetime.now(timezone.utc) + delay
        log.warning("Rate limited; blocking host for %s", delay)
        return state.blocked_until

    async def aclose(self) -> None:
        await self._client.aclose()


def get_http() -> PoliteClient:
    from app.runtime import runtime

    if runtime.http is None:
        runtime.http = PoliteClient()
    return runtime.http
