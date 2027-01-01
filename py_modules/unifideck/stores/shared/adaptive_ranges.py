"""Learn short response limits per CDN and fetch at most two ranges at once."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .install_markers import JsonMetaCache

_MIB = 1024 * 1024
_CACHE = "download_hosts.json"
logger = logging.getLogger(__name__)


def _remember(host: str, size: int, parallel: bool) -> None:
    # Never persist the path, signed query, or request headers.
    JsonMetaCache(_CACHE).update_and_save({
        host: {"bytes": size, "parallel": parallel, "until": time.time() + 86400},
    })


@dataclass
class RangePlan:
    size: int = 0
    parallel: bool = True
    failures: int = 0
    successes: int = 0
    host: str = ""

    async def select(self, url: str) -> None:
        host = urlsplit(url).hostname or ""
        if host == self.host:
            return
        self.host = host
        cached = (await asyncio.to_thread(JsonMetaCache, _CACHE)).get(host)
        if not self.size and isinstance(cached, dict):
            expires = cached.get("until")
            size = cached.get("bytes")
            if (isinstance(expires, (float, int)) and expires > time.time()
                    and isinstance(size, int) and _MIB // 4 <= size <= 4 * _MIB):
                self.size = size
                self.parallel = cached.get("parallel") is True

    def interrupted(self) -> None:
        self.failures += 1
        if self.size:
            self.size = max(_MIB // 4, self.size // 2)
        elif self.failures >= 2:
            self.size = _MIB

    async def measured(self, elapsed: float) -> None:
        # Aim for roughly 1–2 seconds per response, leaving room for jitter.
        if elapsed < 0.8:
            self.size = min(4 * _MIB, self.size * 2)
        elif elapsed > 2.5:
            self.size = max(_MIB // 4, self.size // 2)
        self.successes += 1
        if self.host and (self.successes == 3 or self.successes % 64 == 0):
            await asyncio.to_thread(_remember, self.host, self.size, self.parallel)


async def _read_range(
    session: aiohttp.ClientSession, url: str, start: int, stop: int, total: int, etag: str,
) -> bytes | None:
    span = f"{start}-{stop - 1}"
    headers = {"Range": f"bytes={span}", "If-Range": etag, "Accept-Encoding": "identity"}
    async with session.get(url, headers=headers, allow_redirects=False) as response:
        if (
            response.status != 206 or response.headers.get("ETag") != etag
            or response.headers.get("Content-Range") != f"bytes {span}/{total}"
            or response.headers.get("Content-Encoding", "identity") != "identity"
            or response.content_length != stop - start
        ):
            return None
        data = await response.read()
        return data if len(data) == stop - start else None


def _append(path: Path, offset: int, first: bytes, second: bytes) -> None:
    with path.open("ab") as out:
        if out.tell() != offset:
            raise OSError("Partial download changed during range requests")
        out.write(first)
        out.write(second)


async def fetch_pair(
    session: aiohttp.ClientSession, url: str, path: Path, offset: int,
    size: int, total: int, etag: str,
) -> int:
    """Commit only a contiguous, validated pair. Otherwise retry serially."""
    mid = offset + size
    end = min(total, mid + size)
    first, second = await asyncio.gather(
        _read_range(session, url, offset, mid, total, etag),
        _read_range(session, url, mid, end, total, etag),
        return_exceptions=True,
    )
    if not isinstance(first, bytes) or not isinstance(second, bytes):
        logger.info("Parallel range unavailable; continuing with one request")
        return 0
    await asyncio.to_thread(_append, path, offset, first, second)
    return end - offset
