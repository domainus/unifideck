"""Streaming HTTP archive downloader shared by archive-based storefronts.

Supports RFC 5987 ``Content-Disposition`` filenames (needed for Japanese
DLsite archives), progress callbacks matching ``DownloadWorker``'s dict
schema, cancel-safe partial cleanup, and multi-part downloads.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

_CHUNK_BYTES = 1024 * 1024
_REPORT_INTERVAL_S = 1.0


def parse_content_disposition_filename(header: str) -> str | None:
    """Extract a filename from a ``Content-Disposition`` header.

    Prefers RFC 5987 ``filename*=UTF-8''...`` when present, falling back to
    plain ``filename="..."``.
    """
    if not header:
        return None
    rfc5987 = re.search(
        r"filename\*\s*=\s*(?:[^'\s;]*)'[^'\s;]*'([^;\r\n\"']+)",
        header,
        flags=re.IGNORECASE,
    )
    if rfc5987:
        decoded = urllib.parse.unquote(rfc5987.group(1).strip())
        if decoded:
            return decoded
    plain = re.search(
        r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)',
        header,
        flags=re.IGNORECASE,
    )
    if plain:
        raw = (plain.group(1) or plain.group(2) or "").strip().strip("'\"")
        return raw or None
    return None


def safe_download_filename(
    candidate: str | None,
    *,
    fallback_url: str = "",
    default_name: str = "download.bin",
) -> str:
    """Return a single path component safe to place inside a staging folder."""
    raw = candidate
    if not raw and fallback_url:
        parsed_path = urllib.parse.urlparse(fallback_url).path
        raw = urllib.parse.unquote(Path(parsed_path).name)
    name = Path(raw or "").name.strip()
    if not name or set(name) <= {"."}:
        return default_name
    return name


def build_progress_payload(
    downloaded: int,
    total: int,
    elapsed: float,
) -> dict[str, Any]:
    """Build a ``DOWNLOAD_PROGRESS`` payload in the worker's expected shape."""
    speed_bps = downloaded / elapsed if elapsed > 0 else 0.0
    remaining = max(0, total - downloaded)
    return {
        "phase": "downloading",
        "percentage": round(downloaded / total * 100, 1) if total > 0 else 0.0,
        "downloaded_bytes": downloaded,
        "total_bytes": total,
        "speed_bps": speed_bps,
        "eta_seconds": (
            int(remaining / speed_bps) if speed_bps > 0 and total > 0 else 0
        ),
    }


async def stream_response_to_file(
    resp: aiohttp.ClientResponse,
    dest_path: Path,
    *,
    progress_callback: ProgressCallback | None = None,
    base_downloaded: int = 0,
    total_override: int = 0,
    start_time: float | None = None,
    log_prefix: str = "[HttpDownload]",
) -> int:
    """Stream *resp* body into *dest_path*, removing partials on cancel/error."""
    declared = int(resp.headers.get("Content-Length") or resp.content_length or 0)
    total = total_override if total_override > 0 else (base_downloaded + declared)
    downloaded = 0
    last_report = 0.0
    started = start_time if start_time is not None else time.monotonic()

    try:
        with dest_path.open("wb") as fh:
            async for chunk in resp.content.iter_chunked(_CHUNK_BYTES):
                await asyncio.to_thread(fh.write, chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if progress_callback and now - last_report >= _REPORT_INTERVAL_S:
                    await progress_callback(
                        build_progress_payload(
                            base_downloaded + downloaded,
                            total,
                            now - started,
                        ),
                    )
                    last_report = now
    except BaseException:
        with contextlib.suppress(OSError):
            dest_path.unlink(missing_ok=True)  # noqa: ASYNC240
        logger.info("%s discarded partial download %s", log_prefix, dest_path.name)
        raise

    if progress_callback:
        await progress_callback(
            build_progress_payload(
                base_downloaded + downloaded,
                max(total, base_downloaded + downloaded),
                time.monotonic() - started,
            ),
        )
    return downloaded
