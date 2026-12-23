"""Streaming HTTP archive downloader shared by archive-based storefronts.

Supports RFC 5987 ``Content-Disposition`` filenames (needed for Japanese
DLsite archives), progress callbacks matching ``DownloadWorker``'s dict
schema, HTTP ``Range`` resume with ``.part`` staging + completed-part reuse,
and multi-part downloads.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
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
_PARTS_MANIFEST = ".parts.json"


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


def _load_parts_manifest(staging: Path) -> dict[str, str]:
    manifest = staging / _PARTS_MANIFEST
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        pass
    return {}


def _save_parts_manifest(staging: Path, data: dict[str, str]) -> None:
    manifest = staging / _PARTS_MANIFEST
    with contextlib.suppress(OSError):
        manifest.write_text(json.dumps(data), encoding="utf-8")


def find_completed_staged_part(staging: Path, part_key: str) -> tuple[Path, int] | None:
    """Return ``(path, size)`` if *part_key* was already fully downloaded."""
    name = _load_parts_manifest(staging).get(part_key)
    if not name:
        return None
    dest = staging / name
    try:
        if dest.is_file():
            size = dest.stat().st_size
            if size > 0:
                return dest, size
    except OSError:
        pass
    return None


def _existing_part_offset(staging: Path, part_key: str) -> tuple[str | None, int]:
    name = _load_parts_manifest(staging).get(part_key)
    if not name:
        return None, 0
    part = staging / f"{name}.part"
    try:
        if part.is_file():
            size = part.stat().st_size
            if size > 0:
                return name, size
    except OSError:
        pass
    return name, 0


def _resolve_part_filename(
    resp: aiohttp.ClientResponse,
    known_name: str | None,
    default_name: str,
) -> str:
    cd_name = parse_content_disposition_filename(
        resp.headers.get("Content-Disposition", ""),
    )
    if cd_name:
        return safe_download_filename(cd_name, default_name=default_name)
    if known_name:
        return known_name
    return safe_download_filename(
        None, fallback_url=str(resp.url), default_name=default_name,
    )


async def _try_promote_complete_part(
    resp: aiohttp.ClientResponse,
    staging: Path,
    known_name: str,
    offset: int,
) -> Path | None:
    """Promote ``.part`` on HTTP 416 if it already matches remote size, else drop it."""
    remote_total = parse_content_range_total(resp.headers.get("Content-Range", ""))
    part_path = staging / f"{known_name}.part"
    dest = staging / known_name
    if remote_total > 0 and offset == remote_total and part_path.is_file():
        await asyncio.to_thread(part_path.replace, dest)
        return dest
    with contextlib.suppress(OSError):
        part_path.unlink(missing_ok=True)
    return None


async def _record_part_filename(
    staging: Path, part_key: str, filename: str,
) -> None:
    manifest = await asyncio.to_thread(_load_parts_manifest, staging)
    if manifest.get(part_key) != filename:
        manifest[part_key] = filename
        await asyncio.to_thread(_save_parts_manifest, staging, manifest)


async def _report_reused_part(
    progress_callback: ProgressCallback | None,
    base_downloaded: int,
    size: int,
    total_override: int,
    start_time: float | None,
) -> None:
    if not progress_callback:
        return
    elapsed = max(0.001, time.monotonic() - (start_time or time.monotonic()))
    await progress_callback(
        build_progress_payload(
            base_downloaded + size,
            max(total_override, base_downloaded + size),
            elapsed,
            session_bytes=0,
        ),
    )


class IncompleteDownloadError(RuntimeError):
    """The body stopped early and its prefix can be resumed."""


def preserve_download(error: Exception) -> bool:
    return isinstance(error, (aiohttp.ClientError, TimeoutError, ConnectionError, IncompleteDownloadError))


def _expected_part_size(resp: aiohttp.ClientResponse, offset: int, label: str) -> int | None:
    """Check the response covers every byte requested before appending it."""
    if resp.status == 401:
        raise DownloadLoginError(f"{label}: login expired. Please sign in again.")
    if resp.status == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", ""))
        if match:
            start, end, total = map(int, match.groups())
            if start == offset and start <= end and end + 1 == total:
                return total
        raise RuntimeError(f"{label}: incomplete or mismatched download range.")
    if resp.status != 200:
        if resp.status in {408, 429} or resp.status >= 500:
            raise IncompleteDownloadError(f"{label} returned HTTP {resp.status}")
        raise RuntimeError(f"{label} returned HTTP {resp.status}")
    # aiohttp decodes compressed bodies; Content-Length describes the wire size.
    return None if resp.headers.get("Content-Encoding") else resp.content_length


async def resumable_download_part(
    session: aiohttp.ClientSession,
    url: str,
    *,
    staging: Path,
    part_key: str,
    default_name: str,
    error_label: str,
    progress_callback: ProgressCallback | None = None,
    base_downloaded: int = 0,
    total_override: int = 0,
    start_time: float | None = None,
    log_prefix: str = "[HttpDownload]",
) -> tuple[Path, int]:
    """Download one archive part with HTTP ``Range`` resume and ``.part`` staging."""
    completed = await asyncio.to_thread(find_completed_staged_part, staging, part_key)
    if completed is not None:
        dest, size = completed
        logger.info("%s reusing completed part %s (%d bytes)", log_prefix, dest.name, size)
        await _report_reused_part(
            progress_callback, base_downloaded, size, total_override, start_time,
        )
        return dest, size

    known_name, offset = await asyncio.to_thread(_existing_part_offset, staging, part_key)
    headers = {"Range": f"bytes={offset}-"} if offset > 0 else {}

    async with session.get(url, headers=headers, allow_redirects=True) as resp:
        if resp.status == 416 and known_name and offset > 0:
            promoted = await _try_promote_complete_part(resp, staging, known_name, offset)
            if promoted is not None:
                return promoted, offset
            return await resumable_download_part(
                session, url, staging=staging, part_key=part_key,
                default_name=default_name, error_label=error_label,
                progress_callback=progress_callback,
                base_downloaded=base_downloaded, total_override=total_override,
                start_time=start_time, log_prefix=log_prefix,
            )
        expected = _expected_part_size(resp, offset, error_label)
        resumed = resp.status == 206 and offset > 0
        # Signed URLs can change filenames. A range belongs to the original part.
        filename = known_name if resumed and known_name else _resolve_part_filename(
            resp, known_name, default_name,
        )
        await _record_part_filename(staging, part_key, filename)
        dest, part_path = staging / filename, staging / f"{filename}.part"
        resume_offset = offset if resumed else 0
        if resumed:
            logger.info("%s resuming %s from byte %d", log_prefix, filename, resume_offset)

        written = await stream_response_to_file(
            resp, part_path, progress_callback=progress_callback,
            base_downloaded=base_downloaded + resume_offset,
            total_override=total_override, start_time=start_time,
            log_prefix=log_prefix, append=resumed, preserve_on_cancel=True,
        )
        if expected is not None and resume_offset + written != expected:
            raise IncompleteDownloadError(f"{error_label}: incomplete download.")
        await asyncio.to_thread(part_path.replace, dest)
        return dest, resume_offset + written
