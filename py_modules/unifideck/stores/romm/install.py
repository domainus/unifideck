"""RomM installer — on-demand EmuDeck setup, BIOS sync, ROM/PC download & unpack."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from unifideck.core.types import InstallResult, Result
from unifideck.launcher.emulation.emudeck import EmuDeckManager
from unifideck.launcher.emulation.platforms import RommPlatformSpec, resolve_platform_spec
from unifideck.stores.shared.archive_extract import (
    discard_partial_extract,
    mkdir_p,
    prepare_install_root,
    sanitize_dir_name,
)
from unifideck.stores.shared.archive_validation import require_launch_target
from unifideck.stores.shared.http_download import (
    ProgressCallback,
    find_completed_staged_part,
    resumable_download_part,
)
from unifideck.stores.shared.install_markers import (
    InstallMarkerStore,
    uninstall_marked_game,
)
from unifideck.stores.shared.zip_install import (
    prepare_archive,
    staged_install,
    unpack_install,
)

from .api import RommApiClient, rom_download_url
from .auth import RommAuth
from .bios import ensure_platform_firmware

logger = logging.getLogger(__name__)

STORE_NAME = "romm"
_LOG_PREFIX = "[RommInstaller]"
_ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar", ".tar", ".gz", ".xz")


def _select_rom_file(directory: Path, spec: RommPlatformSpec) -> Path:
    """Pick the best launchable ROM file inside *directory* by extension priority."""
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    if not files:
        raise RuntimeError(f"Extracted archive contains no ROM files in {directory}")
    for ext in spec.rom_extensions:
        for candidate in files:
            if candidate.suffix.lower() == ext:
                return candidate
    return max(files, key=lambda p: p.stat().st_size)


def _is_archive_filename(name: str) -> bool:
    return name.lower().endswith(_ARCHIVE_SUFFIXES)


def _safe_filename(raw: str, fallback: str) -> str:
    cleaned = Path(raw).name.strip()
    return cleaned if cleaned and cleaned not in (".", "..") else fallback


def _unlink_if_file(raw_path: str) -> None:
    rom_file = Path(raw_path)
    if rom_file.is_file():
        with contextlib.suppress(OSError):
            rom_file.unlink()


class RommInstaller:
    """Downloads ROMs/PC games from RomM and prepares EmuDeck emulators & BIOS."""

    def __init__(
        self,
        *,
        api: RommApiClient,
        auth: RommAuth,
        emudeck: EmuDeckManager,
        default_pc_root: str,
        download_dir: str,
        game_lookup: Any,
        library_refresher: Any,
    ) -> None:
        self._api = api
        self._auth = auth
        self._emudeck = emudeck
        self._default_pc_root = Path(default_pc_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._game_lookup = game_lookup
        self._library_refresher = library_refresher
        self._markers = InstallMarkerStore("romm_installed", log_tag="RommInstaller")

    def get_install_info(self, game_id: str) -> dict[str, Any] | None:
        return self._markers.load(game_id)

    def get_installed(self) -> dict[str, dict[str, Any]]:
        return self._markers.load_all()

    async def get_game_size(self, game_id: str) -> int | None:
        meta = await self._resolve_meta(game_id)
        if not meta:
            return None
        raw = meta.get("size_bytes")
        return raw if isinstance(raw, int) and raw > 0 else None

    def _lookup_cached_meta(self, game_id: str) -> dict[str, Any] | None:
        raw = self._game_lookup(game_id) if self._game_lookup else None
        return raw if isinstance(raw, dict) else None

    async def _fetch_single_rom_meta(self, game_id: str) -> dict[str, Any] | None:
        if not self._auth.is_authenticated():
            return None
        with contextlib.suppress(Exception):
            rom = await self._api.get_rom(
                self._auth.server_url,
                game_id,
                auth_headers=self._auth.auth_headers(),
                verify_ssl=self._auth.verify_ssl,
            )
            if not rom:
                return None
            fs_name = str(rom.get("fs_name") or f"{game_id}.zip")
            return {
                "id": str(rom.get("id") or game_id),
                "title": str(rom.get("name") or fs_name),
                "platform_id": int(rom.get("platform_id") or 0),
                "platform_slug": str(rom.get("platform_slug") or ""),
                "platform_fs_slug": str(rom.get("platform_fs_slug") or ""),
                "fs_name": fs_name,
                "download_url": rom_download_url(self._auth.server_url, game_id, fs_name),
                "size_bytes": int(rom.get("fs_size_bytes") or 0),
            }
        return None

    async def _resolve_meta(self, game_id: str) -> dict[str, Any] | None:
        cached = self._lookup_cached_meta(game_id)
        if cached and cached.get("fs_name"):
            return cached
        if self._library_refresher is not None:
            with contextlib.suppress(Exception):
                await self._library_refresher()
            refreshed = self._lookup_cached_meta(game_id)
            if refreshed and refreshed.get("fs_name"):
                return refreshed
        return await self._fetch_single_rom_meta(game_id) or cached

    async def _download_rom_artifact(
        self,
        meta: dict[str, Any],
        *,
        staging: Path,
        progress_callback: ProgressCallback | None,
    ) -> Path:
        await asyncio.to_thread(mkdir_p, staging)
        rom_id = str(meta.get("id") or "")
        file_name = _safe_filename(str(meta.get("fs_name") or ""), f"{rom_id}.zip")
        url = str(meta.get("download_url") or rom_download_url(self._auth.server_url, rom_id, file_name))
        part_key = f"rom_{rom_id}_{file_name}"

        completed = await asyncio.to_thread(find_completed_staged_part, staging, part_key)
        if completed is not None:
            return completed[0]

        started = time.monotonic()
        expected = int(meta.get("size_bytes") or 0)
        async with self._api.create_download_session(
            auth_headers=self._auth.auth_headers(),
            verify_ssl=self._auth.verify_ssl,
        ) as session:
            dest, _written = await resumable_download_part(
                session,
                url,
                staging=staging,
                part_key=part_key,
                default_name=file_name,
                error_label=f"RomM download {file_name}",
                progress_callback=progress_callback,
                base_downloaded=0,
                total_override=expected,
                start_time=started,
                log_prefix=_LOG_PREFIX,
            )
            return dest

    async def _place_emulated_rom(
        self,
        *,
        game_id: str,
        title: str,
        downloaded: Path,
        orig_name: str,
        rom_dir: Path,
        staging: Path,
        spec: RommPlatformSpec,
        progress_callback: ProgressCallback | None,
    ) -> tuple[Path, Path, bool]:
        await asyncio.to_thread(mkdir_p, rom_dir)
        should_extract = (not spec.keep_archive) and _is_archive_filename(orig_name)
        if should_extract:
            game_dir = rom_dir / sanitize_dir_name(title, fallback=game_id)
            await discard_partial_extract(game_dir, store_name=STORE_NAME, game_id=game_id)
            await asyncio.to_thread(mkdir_p, game_dir)
            await unpack_install([downloaded], game_dir, staging, progress_callback)
            rom_file = await asyncio.to_thread(_select_rom_file, game_dir, spec)
            return rom_file, game_dir, False
        rom_file = rom_dir / orig_name
        await asyncio.to_thread(shutil.move, str(downloaded), str(rom_file))
        return rom_file, rom_dir, True

    async def _install_emulated(
        self,
        game_id: str,
        meta: dict[str, Any],
        spec: RommPlatformSpec,
        *,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        title = str(meta.get("title") or game_id)
        platform_id = int(meta.get("platform_id") or 0)

        await self._emudeck.ensure_emulator(spec)
        paths = self._emudeck.ensure_folders()
        await ensure_platform_firmware(
            self._api,
            self._auth,
            platform_id=platform_id,
            spec=spec,
            bios_root=paths.bios_dir,
        )

        staging = self._download_dir / sanitize_dir_name(game_id, fallback="romm")
        downloaded = await self._download_rom_artifact(
            meta, staging=staging, progress_callback=progress_callback,
        )
        orig_name = _safe_filename(str(meta.get("fs_name") or downloaded.name), downloaded.name)
        rom_file, install_root, single_file = await self._place_emulated_rom(
            game_id=game_id,
            title=title,
            downloaded=downloaded,
            orig_name=orig_name,
            rom_dir=paths.roms_dir / spec.rom_subdir,
            staging=staging,
            spec=spec,
            progress_callback=progress_callback,
        )
        await asyncio.to_thread(shutil.rmtree, staging, True)
        self._markers.save(
            game_id,
            {
                "rom_id": game_id,
                "title": title,
                "install_path": str(install_root),
                "exe_path": str(rom_file),
                "platform_id": platform_id,
                "platform_slug": str(meta.get("platform_slug") or ""),
                "platform_fs_slug": str(meta.get("platform_fs_slug") or ""),
                "emulator_id": spec.emulator_id,
                "is_emulated": True,
                "single_file_rom": single_file,
            },
        )
        return InstallResult(
            success=True,
            store=STORE_NAME,
            game_id=game_id,
            install_path=str(install_root),
            metadata={"exe_path": str(rom_file), "title": title},
        )

    async def _install_pc(
        self,
        game_id: str,
        meta: dict[str, Any],
        *,
        install_path: str | None,
        local_archive: str | None,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        title = str(meta.get("title") or game_id)
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_pc_root,
        )
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="romm")
        created_dir: Path | None = None
        try:
            async with staged_install(staging, local_archive) as local:
                downloaded = (
                    local
                    if local
                    else [
                        await self._download_rom_artifact(
                            meta, staging=staging, progress_callback=progress_callback,
                        )
                    ]
                )
                game_dir, created_dir = await prepare_archive(
                    downloaded,
                    target_root,
                    title,
                    game_id,
                    store=STORE_NAME,
                    label="RomM",
                    local=bool(local),
                    progress=progress_callback,
                )
                await unpack_install(downloaded, game_dir, staging, progress_callback)
                prefer_native = str(meta.get("platform_slug") or "").lower() == "linux"
                exe = await asyncio.to_thread(
                    require_launch_target, game_dir, prefer_native=prefer_native, title=title,
                )
        except Exception:
            await discard_partial_extract(created_dir, store_name=STORE_NAME, game_id=game_id)
            raise

        self._markers.save(
            game_id,
            {
                "rom_id": game_id,
                "title": title,
                "install_path": str(game_dir),
                "exe_path": exe,
                "platform_id": int(meta.get("platform_id") or 0),
                "platform_slug": str(meta.get("platform_slug") or ""),
                "platform_fs_slug": str(meta.get("platform_fs_slug") or ""),
                "emulator_id": "pc",
                "is_emulated": False,
                "single_file_rom": False,
            },
        )
        return InstallResult(
            success=True,
            store=STORE_NAME,
            game_id=game_id,
            install_path=str(game_dir),
            metadata={"exe_path": exe, "title": title},
        )

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        local_archive: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        if not self._auth.is_authenticated():
            return InstallResult(success=False, error="RomM is not connected", store=STORE_NAME, game_id=game_id)
        meta = await self._resolve_meta(game_id)
        if not meta:
            return InstallResult(success=False, error=f"ROM {game_id} not found", store=STORE_NAME, game_id=game_id)

        spec = resolve_platform_spec(
            str(meta.get("platform_slug") or ""),
            str(meta.get("platform_fs_slug") or ""),
        )
        try:
            if spec is not None and not spec.is_pc:
                return await self._install_emulated(
                    game_id, meta, spec, progress_callback=progress_callback,
                )
            return await self._install_pc(
                game_id,
                meta,
                install_path=install_path,
                local_archive=local_archive,
                progress_callback=progress_callback,
            )
        except Exception as exc:
            logger.exception("%s install failed for %s", _LOG_PREFIX, game_id)
            return InstallResult(success=False, error=str(exc), store=STORE_NAME, game_id=game_id)

    async def cleanup_partial_download(self, game_id: str) -> None:
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="romm")
        await asyncio.to_thread(shutil.rmtree, staging, True)

    async def uninstall_game(self, game_id: str) -> Result:
        marker = self._markers.load(game_id)
        if marker and marker.get("single_file_rom"):
            rom_raw = str(marker.get("exe_path") or "").strip()
            if rom_raw:
                await asyncio.to_thread(_unlink_if_file, rom_raw)
            self._markers.remove(game_id)
            return Result(success=True, store=STORE_NAME)
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)
