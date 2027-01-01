"""HTTP archive response headers, byte streaming and progress reporting."""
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

from .archive_validation import DownloadLoginError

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


def parse_content_range_total(header: str) -> int:
    """Return total byte size from a ``Content-Range`` header, or 0."""
    if not header:
        return 0
    match = re.search(r"/(\d+)\s*$", header.strip())
    return int(match.group(1)) if match else 0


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
    *,
    session_bytes: int | None = None,
) -> dict[str, Any]:
    """Build a ``DOWNLOAD_PROGRESS`` payload in the worker's expected shape."""
    measured = downloaded if session_bytes is None else session_bytes
    speed_bps = measured / elapsed if elapsed > 0 else 0.0
    remaining = max(0, total - downloaded)
    return {
        "phase": "downloading",
        "phase_message": "",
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
    append: bool = False,
    preserve_on_cancel: bool = False,
) -> int:
    """Stream *resp* body into *dest_path*, optionally appending for resume."""
    declared = int(resp.headers.get("Content-Length") or resp.content_length or 0)
    total = total_override if total_override > 0 else (base_downloaded + declared)
    downloaded = 0
    last_report = 0.0
    started = start_time if start_time is not None else time.monotonic()
    mode = "ab" if append else "wb"

    try:
        with dest_path.open(mode) as fh:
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
                            session_bytes=downloaded,
                        ),
                    )
                    last_report = now
    except asyncio.CancelledError:
        if preserve_on_cancel:
            logger.info(
                "%s preserved partial download %s (%d bytes written this run)",
                log_prefix, dest_path.name, downloaded,
            )
        else:
            with contextlib.suppress(OSError):
                dest_path.unlink(missing_ok=True)  # noqa: ASYNC240
            logger.info("%s discarded partial download %s", log_prefix, dest_path.name)
        raise
    except BaseException:
        if not preserve_on_cancel:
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
                session_bytes=downloaded,
            ),
        )
    return downloaded


class IncompleteDownloadError(RuntimeError):
    """The body stopped early and its prefix can be resumed."""


def preserve_download(error: Exception) -> bool:
    return isinstance(error, (aiohttp.ClientError, TimeoutError, ConnectionError, IncompleteDownloadError))


def _range_total(resp: aiohttp.ClientResponse, offset: int, label: str,
                 range_bytes: int, known_total: int | None) -> int:
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", ""))
    if match:
        start, end, total = map(int, match.groups())
        stop = min(offset + range_bytes, total) if range_bytes else total
        if (
            start == offset and start <= end and end + 1 == stop
            and known_total in (None, total)
            and (not range_bytes or resp.content_length in (None, stop - offset))
        ):
            return total
    raise IncompleteDownloadError(f"{label}: incomplete or mismatched download range.")


def _expected_part_size(
    resp: aiohttp.ClientResponse, offset: int, label: str,
    range_bytes: int = 0, known_total: int | None = None,
) -> int | None:
    """Check the response covers every byte requested before appending it."""
    if resp.status == 401:
        raise DownloadLoginError(f"{label}: login expired. Please sign in again.")
    if resp.status == 206:
        return _range_total(resp, offset, label, range_bytes, known_total)
    if resp.status != 200:
        if resp.status in {408, 429} or resp.status >= 500:
            raise IncompleteDownloadError(f"{label} returned HTTP {resp.status}")
        raise RuntimeError(f"{label} returned HTTP {resp.status}")
    # aiohttp decodes compressed bodies; Content-Length describes the wire size.
    return None if resp.headers.get("Content-Encoding") else resp.content_length
