"""DLsite install pipeline — resolve plan, download parts, extract, register."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from unifideck.core.types import InstallResult, Result
from unifideck.stores.shared.archive_extract import (
    allocate_ascii_game_dir,
    discard_partial_extract,
    mkdir_p,
    prepare_install_root,
    sanitize_dir_name,
    unpack_or_stage,
    zip_install_size,
)
from unifideck.stores.shared.http_download import (
    ProgressCallback,
    resumable_download_part,
)
from unifideck.stores.shared.install_markers import (
    InstallMarkerStore,
    uninstall_marked_game,
)
from unifideck.stores.shared.install_target import announce_install_target
from unifideck.stores.shared.launch_target import find_executable

from .api import (
    DlsiteApiClient,
    DlsiteAuthError,
    DlsiteDownloadPlan,
    DlsiteSerialNumber,
)

logger = logging.getLogger(__name__)

STORE_NAME = "dlsite"
_LOG_PREFIX = "[DlsiteInstaller]"


def _write_serial_file(
    game_dir: Path, serials: tuple[DlsiteSerialNumber, ...],
) -> Path | None:
    """Save work serial numbers into the game dir (owner-readable only)."""
    if not serials:
        return None
    path = game_dir / ".unifideck_serial.txt"
    lines = [f"{s.label}: {s.value}" for s in serials]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def _check_downloads(game_id: str, files: list[Path]) -> None:
    # DLsite can redirect to an HTTP 200 notice. Check staged parts too, since
    # unpack_or_stage intentionally accepts standalone files without an archive.
    for path in files:
        with path.open("rb") as stream:
            header = stream.read(1024).removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        if path.name == "restricted-access-notice":
            raise RuntimeError(f"DLsite restricted access to {game_id} from this region.")
        if header.startswith((b"<!doctype html", b"<html")):
            raise RuntimeError(
                f"DLsite returned a web page instead of {game_id}. "
                "Check your sign-in and access on DLsite."
            )


class DlsiteInstaller:
    """Downloads, unpacks, and tracks installed DLsite games."""

    def __init__(
        self,
        *,
        api: DlsiteApiClient,
        default_install_root: str,
        download_dir: str,
        work_lookup: Any,
    ) -> None:
        self._api = api
        self._default_install_root = Path(default_install_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._work_lookup = work_lookup
        self._markers = InstallMarkerStore("dlsite_installed", log_tag="DlsiteInstaller")

    def get_install_info(self, game_id: str) -> dict[str, Any] | None:
        return self._markers.load(game_id)

    def get_installed(self) -> dict[str, dict[str, Any]]:
        return self._markers.load_all()

    async def get_game_size(self, game_id: str) -> int | None:
        cached = self._work_lookup(game_id) if self._work_lookup else None
        size = (cached or {}).get("size_bytes")
        return int(size) if isinstance(size, int) and size > 0 else None

    async def _extract_and_register(
        self,
        *,
        game_id: str,
        title: str,
        plan: DlsiteDownloadPlan,
        downloaded_files: list[Path],
        game_dir: Path,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        primary = downloaded_files[0]
        await announce_install_target(
            progress_callback,
            game_dir,
            await asyncio.to_thread(zip_install_size, primary),
        )
        await unpack_or_stage(
            downloaded_files, game_dir, fallback_zip_encoding="cp932",
        )
        serial_path: Path | None = None
        if plan.serial_numbers:
            serial_path = await asyncio.to_thread(
                _write_serial_file, game_dir, plan.serial_numbers,
            )
        exe_path = await asyncio.to_thread(
            find_executable,
            str(game_dir),
            prefer_native=False,
            title=title,
        )
        cached = self._work_lookup(game_id) if self._work_lookup else None
        installed_revision = str((cached or {}).get("revision") or "")
        self._markers.save(
            game_id,
            {
                "title": title,
                "install_path": str(game_dir),
                "exe_path": exe_path or "",
                "installed_revision": installed_revision,
                "has_serial": bool(plan.serial_numbers),
                "serial_path": str(serial_path) if serial_path else "",
                "serial_count": len(plan.serial_numbers),
            },
        )
        return InstallResult(
            success=True,
            store=STORE_NAME,
            game_id=game_id,
            install_path=str(game_dir),
            metadata={
                "exe_path": exe_path or "",
                "title": title,
                "serial_path": str(serial_path) if serial_path else "",
                "serial_count": len(plan.serial_numbers),
            },
        )

    def _cached_work_info(self, game_id: str) -> tuple[str, int, Path]:
        cached = self._work_lookup(game_id) if self._work_lookup else None
        title = str((cached or {}).get("title") or game_id)
        expected_total = int((cached or {}).get("size_bytes") or 0)
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="work")
        return title, expected_total, staging

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        """Download and install *game_id* into *install_path*."""
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_install_root,
        )
        title, expected_total, staging = self._cached_work_info(game_id)
        created_dir: Path | None = None
        preserve_staging = False
        try:
            plan = await self._api.resolve_download_plan(game_id)
            downloaded_files = await self._download_plan_files(
                plan,
                staging=staging,
                expected_total=expected_total,
                progress_callback=progress_callback,
            )
            await asyncio.to_thread(_check_downloads, game_id, downloaded_files)
            if progress_callback:
                await progress_callback({"phase": "extracting"})
            game_dir, created_dir = await asyncio.to_thread(
                allocate_ascii_game_dir,
                target_root,
                title,
                game_id,
                store_name=STORE_NAME,
                display_label="DLsite",
            )
            return await self._extract_and_register(
                game_id=game_id,
                title=title,
                plan=plan,
                downloaded_files=downloaded_files,
                game_dir=game_dir,
                progress_callback=progress_callback,
            )
        except asyncio.CancelledError:
            preserve_staging = True
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            raise
        except Exception as exc:
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            logger.exception("%s install_game(%s) failed", _LOG_PREFIX, game_id)
            return InstallResult(
                success=False,
                error=str(exc),
                store=STORE_NAME,
                game_id=game_id,
                metadata={"auth_expired": isinstance(exc, DlsiteAuthError)},
            )
        finally:
            if not preserve_staging:
                with contextlib.suppress(OSError):
                    shutil.rmtree(staging, ignore_errors=True)

    async def cleanup_partial_download(self, game_id: str) -> None:
        """Delete preserved staging files when the user explicitly cancels."""
        _, _, staging = self._cached_work_info(game_id)
        await asyncio.to_thread(shutil.rmtree, staging, True)

    async def uninstall_game(self, game_id: str) -> Result:
        """Remove the extracted game directory and its marker."""
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)

    async def _download_plan_files(
        self,
        plan: DlsiteDownloadPlan,
        *,
        staging: Path,
        expected_total: int,
        progress_callback: ProgressCallback | None,
    ) -> list[Path]:
        await asyncio.to_thread(mkdir_p, staging)
        files: list[Path] = []
        downloaded_so_far = 0
        started = time.monotonic()

        async with self._api.create_download_session() as session:
            for index, url in enumerate(plan.urls, start=1):
                default_name = (
                    f"{plan.work_id}.part{index}.bin"
                    if len(plan.urls) > 1
                    else f"{plan.work_id}.zip"
                )
                dest, part_size = await resumable_download_part(
                    session,
                    url,
                    staging=staging,
                    part_key=f"part{index}",
                    default_name=default_name,
                    error_label=f"DLsite download part {index}",
                    progress_callback=progress_callback,
                    base_downloaded=downloaded_so_far,
                    total_override=expected_total if len(plan.urls) > 1 else 0,
                    start_time=started,
                    log_prefix=_LOG_PREFIX,
                )
                downloaded_so_far += part_size
                files.append(dest)
        return files
