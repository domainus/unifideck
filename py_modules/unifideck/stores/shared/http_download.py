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
import threading
import time
import urllib.parse
from collections import Counter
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
_MANIFEST_LOCK = threading.Lock()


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
            # Older versions could assign the same file to multiple parts.
            names = Counter(v.casefold() for v in data.values() if isinstance(v, str))
            return {
                k: v for k, v in data.items()
                if isinstance(v, str) and names[v.casefold()] == 1
            }
    except (OSError, ValueError):
        pass
    return {}


def _save_parts_manifest(staging: Path, data: dict[str, str]) -> None:
    manifest = staging / _PARTS_MANIFEST
    tmp = staging / ".parts.json.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(manifest)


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


def _part_meta_path(staging: Path, filename: str) -> Path:
    return staging / f"{filename}.part.meta"


def _extract_resume_validator(headers: Any) -> str | None:
    """Return an RFC 9110 ``If-Range`` validator (strong ETag or Last-Modified)."""
    etag = str(headers.get("ETag") or headers.get("etag") or "").strip()
    if etag and not etag.lower().startswith("w/"):
        return etag
    last_mod = str(headers.get("Last-Modified") or headers.get("last-modified") or "").strip()
    return last_mod or None


def _validator_changed(saved: str | None, headers: Any) -> bool:
    if not saved:
        return False
    current = _extract_resume_validator(headers)
    return bool(current and current != saved)


def _existing_part_state(staging: Path, part_key: str) -> tuple[str | None, int, str | None]:
    name = _load_parts_manifest(staging).get(part_key)
    if not name:
        return None, 0, None
    part = staging / f"{name}.part"
    try:
        if part.is_file():
            size = part.stat().st_size
            if size > 0:
                meta = _part_meta_path(staging, name)
                validator = meta.read_text(encoding="utf-8").strip() if meta.is_file() else ""
                return name, size, validator or None
    except OSError:
        pass
    return name, 0, None


def _discard_part(staging: Path, filename: str) -> None:
    for path in (staging / f"{filename}.part", _part_meta_path(staging, filename)):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _finalize_part(staging: Path, filename: str) -> Path:
    dest = staging / filename
    (staging / f"{filename}.part").replace(dest)
    with contextlib.suppress(OSError):
        _part_meta_path(staging, filename).unlink(missing_ok=True)
    return dest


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
    saved_validator: str | None = None,
) -> Path | None:
    """Promote ``.part`` on HTTP 416 if it already matches remote size and validator."""
    remote_total = parse_content_range_total(resp.headers.get("Content-Range", ""))
    part_path = staging / f"{known_name}.part"
    if (
        not _validator_changed(saved_validator, resp.headers)
        and remote_total > 0
        and offset == remote_total
        and part_path.is_file()
    ):
        return await asyncio.to_thread(_finalize_part, staging, known_name)
    await asyncio.to_thread(_discard_part, staging, known_name)
    return None


def _record_part_filename(
    staging: Path, part_key: str, filename: str, validator: str | None = None,
) -> str:
    # Reserve both the published name and the partial file before streaming.
    with _MANIFEST_LOCK:
        manifest = _load_parts_manifest(staging)
        if manifest.get(part_key) != filename:
            used = {_PARTS_MANIFEST, ".parts.json.tmp"}
            for name in manifest.values():
                folded = name.casefold()
                used.update((folded, folded + ".part", folded + ".part.meta"))
            original = Path(filename)
            index = 1
            while (
                filename.casefold() in used
                or filename.casefold() + ".part" in used
                or filename.casefold() + ".part.meta" in used
            ):
                index += 1
                filename = f"{original.stem}-{index}{original.suffix}"
            manifest[part_key] = filename
            _save_parts_manifest(staging, manifest)
        meta = _part_meta_path(staging, filename)
        if validator:
            meta.write_text(validator, encoding="utf-8")
        else:
            with contextlib.suppress(OSError):
                meta.unlink(missing_ok=True)
        return filename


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


def _resume_request_state(
    staging: Path, part_key: str,
) -> tuple[str | None, int, str | None, dict[str, str]]:
    known_name, offset, validator = _existing_part_state(staging, part_key)
    headers: dict[str, str] = {}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"
        if validator:
            headers["If-Range"] = validator
    return known_name, offset, validator, headers


def _prepare_part_target(
    staging: Path,
    part_key: str,
    resp: aiohttp.ClientResponse,
    known_name: str | None,
    default_name: str,
    resumed: bool,
) -> tuple[str, Path]:
    # Signed URLs can change filenames. A range belongs to the original part.
    raw_name = known_name if resumed and known_name else _resolve_part_filename(
        resp, known_name, default_name,
    )
    filename = _record_part_filename(
        staging, part_key, raw_name, _extract_resume_validator(resp.headers),
    )
    return filename, staging / f"{filename}.part"


async def _stream_verified_part(
    resp: aiohttp.ClientResponse,
    *,
    staging: Path,
    part_key: str,
    known_name: str | None,
    offset: int,
    default_name: str,
    error_label: str,
    progress_callback: ProgressCallback | None,
    base_downloaded: int,
    total_override: int,
    start_time: float | None,
    log_prefix: str,
) -> tuple[Path, int]:
    expected = _expected_part_size(resp, offset, error_label)
    resumed = resp.status == 206 and offset > 0
    filename, part_path = await asyncio.to_thread(
        _prepare_part_target, staging, part_key, resp, known_name, default_name, resumed,
    )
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
    dest = await asyncio.to_thread(_finalize_part, staging, filename)
    return dest, resume_offset + written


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

    for _attempt in range(2):
        known_name, offset, validator, headers = await asyncio.to_thread(
            _resume_request_state, staging, part_key,
        )
        async with session.get(url, headers=headers, allow_redirects=True) as resp:
            if resp.status == 416 and known_name and offset > 0:
                promoted = await _try_promote_complete_part(
                    resp, staging, known_name, offset, validator,
                )
                if promoted is not None:
                    return promoted, offset
                continue
            if resp.status == 206 and known_name and _validator_changed(validator, resp.headers):
                logger.info("%s remote file changed for %s; restarting from byte 0", log_prefix, known_name)
                await asyncio.to_thread(_discard_part, staging, known_name)
                continue
            return await _stream_verified_part(
                resp, staging=staging, part_key=part_key, known_name=known_name,
                offset=offset, default_name=default_name, error_label=error_label,
                progress_callback=progress_callback, base_downloaded=base_downloaded,
                total_override=total_override, start_time=start_time, log_prefix=log_prefix,
            )
    raise RuntimeError(f"{error_label}: could not establish a consistent download range.")
