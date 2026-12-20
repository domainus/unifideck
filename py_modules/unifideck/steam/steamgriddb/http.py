"""Rate-limited, backoff-aware HTTP GET helper for SteamGridDB API v2.

Centralises every SteamGridDB API call (autocomplete search + asset
fetches) behind:

* :data:`SGDB_API_GATE` — process-wide :class:`RateLimitGate`. When any
  worker receives HTTP 429 or a transient 5xx, it trips the shared gate
  so every concurrent worker pauses together instead of stampeding the
  API during a rate-limit window.
* Per-loop concurrency cap + polite spacing so large libraries (500+
  games) stream cleanly without triggering burst throttling.
* Exponential backoff with jitter honouring numeric and HTTP-date
  ``Retry-After`` headers (clamped to :data:`MAX_RETRY_AFTER_S`).
* Fast fail on HTTP 401/403 (revoked/invalid API key) so we never burn
  retries against a rejected key.
"""
from __future__ import annotations

import asyncio
import email.utils
import logging
import random
import time
from typing import TYPE_CHECKING, Any

from unifideck.steam.http_retry import RateLimitGate

if TYPE_CHECKING:
    import aiohttp

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_AUTH_FAIL = frozenset({401, 403})
HTTP_TOO_MANY = 429
HTTP_RETRYABLE_5XX = frozenset({500, 502, 503, 504})

MAX_RETRIES = 4
RETRY_BASE_S = 1.5
MAX_RETRY_AFTER_S = 60.0
MIN_REQUEST_SPACING_S = 0.12
MAX_CONCURRENT_REQUESTS = 4

# Process-wide gate shared across every SGDB search and asset request.
SGDB_API_GATE = RateLimitGate()

_loop_semaphores: dict[int, asyncio.Semaphore] = {}
_last_request_at = 0.0


def _loop_semaphore() -> asyncio.Semaphore:
    """Return a concurrency semaphore bound to the running event loop."""
    loop = asyncio.get_running_loop()
    key = id(loop)
    sem = _loop_semaphores.get(key)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        _loop_semaphores[key] = sem
    return sem


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse a numeric or HTTP-date ``Retry-After`` header, clamped."""
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        return max(0.0, min(secs, MAX_RETRY_AFTER_S))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        delta = dt.timestamp() - time.time()
        return max(0.0, min(delta, MAX_RETRY_AFTER_S))
    except (TypeError, ValueError, OverflowError):
        return None


def _compute_backoff(
    status: int,
    retry_after_header: str | None,
    attempt: int,
) -> float:
    """Calculate backoff delay (seconds) with jitter for a retryable status."""
    server_delay = parse_retry_after(retry_after_header) if status == HTTP_TOO_MANY else None
    base = server_delay if server_delay is not None else min(RETRY_BASE_S * (2**attempt), MAX_RETRY_AFTER_S)
    jitter = random.uniform(0.0, 0.75)  # noqa: S311
    return base + jitter


async def _pace_request() -> None:
    """Enforce a polite minimum interval between outbound SGDB requests."""
    global _last_request_at
    if MIN_REQUEST_SPACING_S <= 0:
        return
    now = time.monotonic()
    wait_s = (_last_request_at + MIN_REQUEST_SPACING_S) - now
    if wait_s > 0:
        _last_request_at = now + wait_s
        await asyncio.sleep(wait_s)
    else:
        _last_request_at = now


async def _fetch_once(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str],
    params: dict[str, str] | None,
    client_timeout: aiohttp.ClientTimeout,
    gate: RateLimitGate,
) -> tuple[int, dict[str, Any] | None, str | None]:
    """Execute one paced, concurrency-limited GET and return ``(status, json, retry_after)``."""
    async with _loop_semaphore():
        await gate.wait()
        await _pace_request()
        async with session.get(url, headers=headers, params=params, timeout=client_timeout) as resp:
            if resp.status == HTTP_OK:
                payload = await resp.json()
                return resp.status, payload if isinstance(payload, dict) else None, None
            return resp.status, None, resp.headers.get("Retry-After")


def _should_retry_status(status: int, attempt: int, max_retries: int) -> bool:
    """Return True when ``status`` is a retryable throttle/5xx within the retry budget."""
    return attempt < max_retries and (status == HTTP_TOO_MANY or status in HTTP_RETRYABLE_5XX)


def _retry_delay_for_status(
    status: int,
    retry_after: str | None,
    attempt: int,
    max_retries: int,
    log_tag: str,
) -> float | None:
    """Log non-200 status and return backoff delay if retryable, else None."""
    if status in HTTP_AUTH_FAIL:
        logger.warning("%s → HTTP %d (API key rejected)", log_tag, status)
        return None
    if not _should_retry_status(status, attempt, max_retries):
        level = logging.WARNING if status == HTTP_TOO_MANY or status >= 500 else logging.DEBUG
        logger.log(level, "%s → HTTP %d", log_tag, status)
        return None
    return _compute_backoff(status, retry_after, attempt)


def _retry_delay_for_error(
    exc: Exception,
    attempt: int,
    max_retries: int,
    log_tag: str,
) -> float | None:
    """Log transport error and return backoff delay if retryable, else None."""
    if attempt >= min(2, max_retries):
        logger.warning("%s failed: %s: %s", log_tag, type(exc).__name__, exc)
        return None
    delay = _compute_backoff(0, None, attempt)
    logger.debug(
        "%s transient error (%s), retry %d in %.1fs",
        log_tag, type(exc).__name__, attempt + 1, delay,
    )
    return delay


async def sgdb_get_json(
    session: aiohttp.ClientSession,
    url: str,
    api_key: str,
    *,
    params: dict[str, str] | None = None,
    timeout_sec: int = 30,
    log_tag: str = "[sgdb]",
    gate: RateLimitGate = SGDB_API_GATE,
    max_retries: int = MAX_RETRIES,
) -> dict[str, Any] | None:
    """GET ``url`` from SteamGridDB with shared 429/5xx backoff and pacing.

    Returns the decoded JSON dict on HTTP 200, or ``None`` on auth failure,
    404, exhausted retries, or transport error. Never raises.
    """
    import aiohttp

    headers = {"Authorization": f"Bearer {api_key}"}
    timeout = aiohttp.ClientTimeout(total=timeout_sec)

    for attempt in range(max_retries + 1):
        await gate.wait()
        try:
            status, payload, retry_after = await _fetch_once(
                session, url, headers, params, timeout, gate,
            )
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as exc:
            delay = _retry_delay_for_error(exc, attempt, max_retries, log_tag)
            if delay is None:
                return None
            await asyncio.sleep(delay)
            continue

        if status == HTTP_OK:
            return payload

        delay = _retry_delay_for_status(status, retry_after, attempt, max_retries, log_tag)
        if delay is None:
            return None

        gate.trip(delay)
        logger.warning(
            "%s rate-limited/throttled (HTTP %d); backing off %.1fs (retry %d/%d)",
            log_tag, status, delay, attempt + 1, max_retries,
        )
        await asyncio.sleep(delay)

    return None
