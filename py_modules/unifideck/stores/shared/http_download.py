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
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from .adaptive_ranges import RangePlan, fetch_pair
from .http_stream import (
    _CHUNK_BYTES,
    IncompleteDownloadError,
    ProgressCallback,
    _expected_part_size,
    build_progress_payload,
    parse_content_disposition_filename,
    parse_content_range_total,
    preserve_download,
    safe_download_filename,
    stream_response_to_file,
)

__all__ = [
    "IncompleteDownloadError",
    "ProgressCallback",
    "build_progress_payload",
    "find_completed_staged_part",
    "parse_content_disposition_filename",
    "parse_content_range_total",
    "preserve_download",
    "resumable_download_part",
    "safe_download_filename",
    "stream_response_to_file",
]

logger = logging.getLogger(__name__)

_PARTS_MANIFEST = ".parts.json"
_MANIFEST_LOCK = threading.Lock()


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
    expected: int | None,
    range_bytes: int,
) -> tuple[Path, int] | None:
    resumed = resp.status == 206 and offset > 0
    filename, part_path = await asyncio.to_thread(
        _prepare_part_target, staging, part_key, resp, known_name, default_name, resumed,
    )
    resume_offset = offset if resumed else 0
    if resumed and not range_bytes:
        logger.info("%s resuming %s from byte %d", log_prefix, filename, resume_offset)
    written = await stream_response_to_file(
        resp, part_path, progress_callback=progress_callback,
        base_downloaded=base_downloaded + resume_offset,
        total_override=total_override or (base_downloaded + expected if expected else 0),
        start_time=start_time, log_prefix=log_prefix, append=resumed, preserve_on_cancel=True,
    )
    if expected is not None and range_bytes and resp.status == 206:
        if written != min(range_bytes, expected - resume_offset):
            raise IncompleteDownloadError(f"{error_label}: incomplete range.")
        if resume_offset + written < expected:
            return None  # Keep the verified prefix staged for the next range.
    if expected is not None and resume_offset + written != expected:
        raise IncompleteDownloadError(f"{error_label}: incomplete download.")
    dest = await asyncio.to_thread(_finalize_part, staging, filename)
    return dest, resume_offset + written


async def _parallel_step(
    session: aiohttp.ClientSession, url: str, path: Path, offset: int, total: int,
    validator: str | None, plan: RangePlan, progress: ProgressCallback | None,
    base: int, total_override: int,
) -> bool:
    if (not plan.size or not plan.parallel or not validator or not validator.startswith('"')
            or offset + plan.size >= total):
        return False
    started = time.monotonic()
    written = await fetch_pair(session, url, path, offset, plan.size, total, validator)
    if not written:
        plan.parallel = False
        return False
    elapsed = time.monotonic() - started
    if progress:
        data = build_progress_payload(
            base + offset + written, total_override or base + total, elapsed, session_bytes=written,
        )
        await progress(dict(data, phase_message="adaptive:2"))
    await plan.measured(elapsed)
    return True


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
    range_bytes: int = 0,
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

    plan = RangePlan()
    if not range_bytes:
        await plan.select(url)

    async def report(data: dict[str, Any]) -> None:
        if progress_callback:
            if plan.size and not data.get("phase_message"):
                data["phase_message"] = "adaptive:1"
            await progress_callback(data)

    async def transfer() -> tuple[Path, int]:
        return await _PartTransfer(
            session, url, staging, part_key, default_name, error_label, plan, range_bytes,
            report if progress_callback else None, base_downloaded, total_override, start_time, log_prefix,
        ).run()

    return await _retry_interrupted(transfer, staging, part_key, progress_callback, log_prefix, plan)


def _reset_needed(resp: aiohttp.ClientResponse, offset: int, validator: str | None) -> bool:
    return (resp.status == 416 and offset > 0) or (
        resp.status == 206 and _validator_changed(validator, resp.headers)
    )


async def _reset_or_promote(
    resp: aiohttp.ClientResponse, staging: Path, name: str, offset: int,
    validator: str | None, total: int | None, label: str,
) -> Path | None:
    if resp.status == 416:
        if total is not None and offset < total:
            raise IncompleteDownloadError(f"{label}: range rejected before completion.")
        return await _try_promote_complete_part(resp, staging, name, offset, validator)
    await asyncio.to_thread(_discard_part, staging, name)
    return None


async def _response_block(plan: RangePlan, resp: aiohttp.ClientResponse, block: int) -> int:
    if resp.status in (200, 206):
        await plan.select(str(resp.url))
        if not block and plan.size:
            return -1  # Reissue with the CDN's cached range size.
        if block and resp.status == 200:
            plan.size = 0  # Server ignored Range. Consume a fresh whole file.
            return 0
    return block


@dataclass
class _PartTransfer:
    session: aiohttp.ClientSession
    url: str
    staging: Path
    part_key: str
    default_name: str
    error_label: str
    plan: RangePlan
    range_bytes: int
    progress_callback: ProgressCallback | None
    base_downloaded: int
    total_override: int
    start_time: float | None
    log_prefix: str
    known_total: int | None = None
    resets: int = 0

    async def run(self) -> tuple[Path, int]:
        self.request_url = self.url
        while self.resets < 2:
            result = await self._step()
            if result is not None:
                return result
        raise RuntimeError(f"{self.error_label}: could not establish a consistent download range.")

    async def _step(self) -> tuple[Path, int] | None:
        known_name, offset, validator, headers = await asyncio.to_thread(
            _resume_request_state, self.staging, self.part_key,
        )
        block = self.range_bytes or self.plan.size
        if known_name and self.known_total and await _parallel_step(
            self.session, self.request_url, self.staging / f"{known_name}.part", offset, self.known_total,
            validator, self.plan, self.progress_callback, self.base_downloaded, self.total_override,
        ):
            if offset + 2 * block >= self.known_total:
                dest = await asyncio.to_thread(_finalize_part, self.staging, known_name)
                return dest, self.known_total
            return None
        started = time.monotonic()
        if block:
            headers["Range"] = f"bytes={offset}-{offset + block - 1}"
            headers["Accept-Encoding"] = "identity"
        async with self.session.get(self.request_url, headers=headers, allow_redirects=True) as resp:
            return await self._consume(resp, known_name, offset, validator, block, started)

    async def _consume(self, resp: aiohttp.ClientResponse, known_name: str | None,
                       offset: int, validator: str | None, block: int, started: float) -> tuple[Path, int] | None:
        if self.request_url != self.url and resp.status in (401, 403):
            self.request_url = self.url  # Refresh an expired CDN redirect.
            return None
        if known_name and _reset_needed(resp, offset, validator):
            promoted = await _reset_or_promote(
                resp, self.staging, known_name, offset, validator, self.known_total, self.error_label,
            )
            if promoted:
                return promoted, offset
            self.resets += 1
            self.known_total = None
            return None
        if not self.range_bytes:
            block = await _response_block(self.plan, resp, block)
            if block < 0:
                self.request_url = str(resp.url)
                return None
        self.known_total = _expected_part_size(resp, offset, self.error_label, block, self.known_total)
        result = await _stream_verified_part(
            expected=self.known_total, range_bytes=block,
            resp=resp, staging=self.staging, part_key=self.part_key, known_name=known_name,
            offset=offset, default_name=self.default_name, error_label=self.error_label,
            progress_callback=self.progress_callback, base_downloaded=self.base_downloaded,
            total_override=self.total_override, start_time=started if block else self.start_time, log_prefix=self.log_prefix,
        )
        if result is not None:
            return result
        if self.plan.size:
            await self.plan.measured(time.monotonic() - started)
        # Reuse the signed CDN URL only within this transfer.
        self.request_url = str(resp.url)
        return None


async def _retry_interrupted(
    transfer: Callable[[], Awaitable[tuple[Path, int]]],
    staging: Path,
    part_key: str,
    progress: ProgressCallback | None,
    log_prefix: str,
    plan: RangePlan,
) -> tuple[Path, int]:
    # A CDN may end every response early. Allow repeated progress, but
    # bound both stalled connections and servers that ignore Range.
    _, high_water, _ = await asyncio.to_thread(_existing_part_state, staging, part_key)
    stalls = 0
    for attempt in range(64):
        try:
            return await transfer()
        except (aiohttp.ClientPayloadError, aiohttp.ServerDisconnectedError, ConnectionError, TimeoutError) as exc:
            plan.interrupted()
            _, saved, _ = await asyncio.to_thread(_existing_part_state, staging, part_key)
            if saved >= high_water + _CHUNK_BYTES:
                high_water = saved
                stalls = 0
            if stalls >= 5:
                raise
            delay = 2 ** stalls
            stalls += 1
            logger.warning(
                "%s %s after %d saved bytes; retrying in %ds (retry %d)",
                log_prefix, type(exc).__name__, saved, delay, attempt + 1,
            )
            if progress:
                await progress({"phase_message": "reconnecting", "speed_bps": 0, "eta_seconds": 0})
            await asyncio.sleep(delay)
    return await transfer()
