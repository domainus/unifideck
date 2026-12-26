"""DMM Game Player v5 CDN manifest downloader and incremental updater."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from unifideck.stores.shared.archive_extract import (
    allocate_ascii_game_dir,
    mkdir_p,
)
from unifideck.stores.shared.http_download import ProgressCallback

from .dgp_api import (
    DgpAgreementRequiredError,
    DgpFileEntry,
    DgpFileList,
    DmmDgpApiClient,
)

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[DmmDgpInstall]"
_CHUNK_BYTES = 256 * 1024
_DOWNLOAD_CONCURRENCY = 6


@dataclass(frozen=True)
class DgpInstallOutcome:
    """Result of syncing a DMM Game Player title's CDN file list to disk."""

    game_dir: Path
    created_dir: Path | None
    latest_version: str
    total_size: int
    exec_file_name: str = ""


def safe_dgp_file_path(game_dir: Path, local_path: str) -> Path:
    """Resolve *local_path* under *game_dir*, rejecting path traversal."""
    normalized = local_path.replace("\\", "/").lstrip("/")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or any(p == ".." or ":" in p for p in parts):
        raise RuntimeError(f"Unsafe DGP file path: {local_path!r}")
    root = game_dir.resolve()
    target = root.joinpath(*parts).resolve()
    if not target.is_relative_to(root):
        raise RuntimeError(f"DGP file path escapes target directory: {local_path!r}")
    return target


def _is_marked_intact(target: Path, entry: DgpFileEntry) -> bool:
    try:
        st = target.stat()
    except OSError:
        return False
    if st.st_size != entry.size:
        return False
    return entry.timestamp_ms > 0 and (st.st_mtime_ns // 1_000_000) == entry.timestamp_ms


def _verify_file_md5(target: Path, entry: DgpFileEntry) -> bool:
    try:
        if target.stat().st_size != entry.size:
            return False
        digest = hashlib.md5()  # noqa: S324 — DGP manifests publish MD5 checksums
        with target.open("rb") as fh:
            while chunk := fh.read(_CHUNK_BYTES):
                digest.update(chunk)
    except OSError:
        return False
    return not entry.md5_hash or digest.hexdigest() == entry.md5_hash


def _stamp_mtime(target: Path, timestamp_ms: int) -> None:
    if timestamp_ms <= 0:
        return
    try:
        st = target.stat()
        os.utime(target, ns=(st.st_atime_ns, timestamp_ms * 1_000_000))
    except OSError:
        pass


def _select_outdated_files(
    game_dir: Path, entries: tuple[DgpFileEntry, ...],
) -> tuple[list[DgpFileEntry], int]:
    """Apply ``force_delete`` and return ``(missing_or_changed, already_ok_bytes)``."""
    outdated: list[DgpFileEntry] = []
    already_ok = 0
    for entry in entries:
        target = safe_dgp_file_path(game_dir, entry.local_path)
        if entry.force_delete:
            target.unlink(missing_ok=True)
            continue
        if not entry.check_hash:
            if target.is_file():
                already_ok += entry.size
            else:
                outdated.append(entry)
            continue
        if _is_marked_intact(target, entry):
            already_ok += entry.size
            continue
        if target.is_file() and _verify_file_md5(target, entry):
            _stamp_mtime(target, entry.timestamp_ms)
            already_ok += entry.size
            continue
        outdated.append(entry)
    return outdated, already_ok


async def _stream_entry_to_tmp(
    resp: aiohttp.ClientResponse,
    tmp: Path,
    entry: DgpFileEntry,
    on_bytes: Any,
) -> str:
    digest = hashlib.md5()  # noqa: S324 — DGP manifests publish MD5 checksums
    need_hash = bool(entry.check_hash and entry.md5_hash)
    with tmp.open("wb") as fh:
        async for chunk in resp.content.iter_chunked(_CHUNK_BYTES):
            fh.write(chunk)
            if need_hash:
                digest.update(chunk)
            await on_bytes(len(chunk))
    return digest.hexdigest()


async def _download_one_file(
    session: aiohttp.ClientSession,
    file_list: DgpFileList,
    entry: DgpFileEntry,
    game_dir: Path,
    on_bytes: Any,
) -> None:
    target = safe_dgp_file_path(game_dir, entry.local_path)
    await asyncio.to_thread(mkdir_p, target.parent)
    tmp = target.with_name(f".{target.name}.unifideck.part")
    url = f"{file_list.domain}/{entry.url_path}"

    try:
        async with session.get(url, params=file_list.signature_params) as resp:
            if resp.status >= 400:
                raise RuntimeError(
                    f"DGP CDN returned HTTP {resp.status} for {entry.local_path}",
                )
            computed = await _stream_entry_to_tmp(resp, tmp, entry, on_bytes)
        if entry.check_hash and entry.md5_hash and computed != entry.md5_hash:
            raise RuntimeError(f"Checksum mismatch for DGP file {entry.local_path}")
        await asyncio.to_thread(tmp.replace, target)
        await asyncio.to_thread(_stamp_mtime, target, entry.timestamp_ms)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


async def _download_all_files(
    api: DmmDgpApiClient,
    file_list: DgpFileList,
    outdated: list[DgpFileEntry],
    game_dir: Path,
    *,
    already_ok: int,
    total_bytes: int,
    progress_callback: ProgressCallback | None,
) -> None:
    if not outdated:
        return
    done_bytes = already_ok
    started = time.monotonic()
    last_emit = 0.0
    sem = asyncio.Semaphore(_DOWNLOAD_CONCURRENCY)

    async def _on_bytes(count: int) -> None:
        nonlocal done_bytes, last_emit
        done_bytes += count
        if not progress_callback:
            return
        now = time.monotonic()
        if now - last_emit < 0.25 and done_bytes < total_bytes:
            return
        last_emit = now
        elapsed = max(0.01, now - started)
        speed = int(max(0, done_bytes - already_ok) / elapsed)
        pct = min(99.0, (done_bytes / total_bytes) * 100.0) if total_bytes > 0 else 0.0
        await progress_callback({
            "phase": "downloading",
            "progress": pct,
            "bytes_downloaded": done_bytes,
            "total_bytes": total_bytes,
            "speed_bps": speed,
        })

    async with api.create_cdn_session() as session:
        async def _worker(item: DgpFileEntry) -> None:
            async with sem:
                await _download_one_file(session, file_list, item, game_dir, _on_bytes)

        await asyncio.gather(*(_worker(item) for item in outdated))


async def _fetch_install_manifest(
    api: DmmDgpApiClient, product_id: str, game_type: str,
) -> dict[str, Any]:
    try:
        return await api.get_install_info(product_id, game_type)
    except DgpAgreementRequiredError:
        logger.info(
            "%s confirming DGP terms of use for %s (%s)",
            _LOG_PREFIX, product_id, game_type,
        )
        await api.confirm_agreement(product_id, game_type)
        return await api.get_install_info(product_id, game_type)


async def install_dgp_game(
    api: DmmDgpApiClient,
    *,
    game_id: str,
    product_id: str,
    game_type: str,
    title: str,
    target_root: Path,
    existing_dir: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> DgpInstallOutcome:
    """Download or update a DMM Game Player client title into *target_root*."""
    manifest = await _fetch_install_manifest(api, product_id, game_type)
    file_list_url = str(manifest.get("file_list_url") or "")
    sign = str(manifest.get("sign") or "")
    if not file_list_url or not sign:
        raise RuntimeError(f"DGP install manifest missing file_list_url for {product_id}")

    has_existing = bool(
        existing_dir and await asyncio.to_thread(os.path.isdir, existing_dir),
    )
    if has_existing and existing_dir:
        game_dir = Path(existing_dir)
        created_dir: Path | None = None
    else:
        dir_label = str(manifest.get("install_dir") or title or product_id)
        game_dir, created_dir = await asyncio.to_thread(
            allocate_ascii_game_dir,
            target_root,
            dir_label,
            game_id,
            store_name="dmm",
            display_label="FANZA / DMM",
        )
        await asyncio.to_thread(mkdir_p, game_dir)

    file_list = await api.fetch_file_list(sign, file_list_url)
    outdated, already_ok = await asyncio.to_thread(
        _select_outdated_files, game_dir, file_list.files,
    )
    total_bytes = sum(f.size for f in file_list.files if not f.force_delete)
    await _download_all_files(
        api,
        file_list,
        outdated,
        game_dir,
        already_ok=already_ok,
        total_bytes=total_bytes,
        progress_callback=progress_callback,
    )

    exec_file_name = ""
    try:
        launch_info = await api.get_launch_info(product_id, game_type)
        exec_file_name = str(launch_info.get("exec_file_name") or "").strip()
    except Exception as exc:
        logger.debug("%s launch_info probe after install skipped: %s", _LOG_PREFIX, exc)

    return DgpInstallOutcome(
        game_dir=game_dir,
        created_dir=created_dir,
        latest_version=str(manifest.get("latest_version") or ""),
        total_size=int(manifest.get("total_size") or total_bytes),
        exec_file_name=exec_file_name,
    )
