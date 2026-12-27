"""Self-Hosted Store installer — resumable downloads, SHA-256 verification, unpack."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from unifideck.core.types import InstallResult, Result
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

from .api import SelfHostedApiClient
from .auth import SelfHostedAuth

logger = logging.getLogger(__name__)

STORE_NAME = "selfhosted"
_LOG_PREFIX = "[SelfHostedInstaller]"


def _verify_sha256(path: Path, expected: str) -> None:
    if not expected:
        return
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != expected.lower():
        raise RuntimeError(
            f"SHA-256 mismatch for {path.name} (expected {expected[:12]}..., got {actual[:12]}...)"
        )


def _resolve_exe_with_hint(
    game_dir: Path,
    *,
    exe_hint: str,
    prefer_native: bool,
    title: str,
) -> str:
    if exe_hint:
        root = game_dir.resolve()
        candidate = (root / exe_hint.lstrip("/")).resolve()
        try:
            candidate.relative_to(root)
            if candidate.is_file():
                return str(candidate)
        except ValueError:
            pass
    return require_launch_target(game_dir, prefer_native=prefer_native, title=title)


class SelfHostedInstaller:
    """Downloads, verifies, extracts, and registers Self-Hosted Store games."""

    def __init__(
        self,
        *,
        api: SelfHostedApiClient,
        auth: SelfHostedAuth,
        default_install_root: str,
        download_dir: str,
        game_lookup: Any,
        library_refresher: Any,
    ) -> None:
        self._api = api
        self._auth = auth
        self._default_install_root = Path(default_install_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._game_lookup = game_lookup
        self._library_refresher = library_refresher
        self._markers = InstallMarkerStore(
            "selfhosted_installed", log_tag="SelfHostedInstaller",
        )

    def get_install_info(self, game_id: str) -> dict[str, Any] | None:
        return self._markers.load(game_id)

    def get_installed(self) -> dict[str, dict[str, Any]]:
        return self._markers.load_all()

    async def get_game_size(self, game_id: str) -> int | None:
        meta = await self._resolve_meta(game_id)
        size = (meta or {}).get("size_bytes")
        return int(size) if isinstance(size, int) and size > 0 else None

    async def _resolve_meta(self, game_id: str) -> dict[str, Any] | None:
        cached: dict[str, Any] | None = (
            self._game_lookup(game_id) if self._game_lookup else None
        )
        if cached and isinstance(cached.get("files"), list) and cached["files"]:
            return cached
        if self._library_refresher is None:
            return cached
        with contextlib.suppress(Exception):
            await self._library_refresher()
        return self._game_lookup(game_id) if self._game_lookup else None

    async def _download_files(
        self,
        game_id: str,
        file_entries: list[dict[str, Any]],
        *,
        staging: Path,
        progress_callback: ProgressCallback | None,
    ) -> list[Path]:
        await asyncio.to_thread(mkdir_p, staging)
        expected_total = sum(int(f.get("size") or 0) for f in file_entries)
        paths: list[Path] = []
        downloaded_so_far = 0
        started = time.monotonic()

        async with self._api.create_download_session(
            api_token=self._auth.api_token,
            verify_ssl=self._auth.verify_ssl,
        ) as session:
            for index, entry in enumerate(file_entries, start=1):
                name = str(entry.get("name") or f"file_{index}.zip")
                url = str(entry.get("url") or "")
                expected_sha = str(entry.get("sha256") or "")
                part_key = f"file_{index}_{name}"

                completed = await asyncio.to_thread(
                    find_completed_staged_part, staging, part_key,
                )
                if completed is not None:
                    dest, part_size = completed
                    try:
                        await asyncio.to_thread(_verify_sha256, dest, expected_sha)
                        downloaded_so_far += part_size
                        paths.append(dest)
                        continue
                    except RuntimeError:
                        dest.unlink(missing_ok=True)

                dest, part_size = await resumable_download_part(
                    session,
                    url,
                    staging=staging,
                    part_key=part_key,
                    default_name=name,
                    error_label=f"Self-Hosted download {name}",
                    progress_callback=progress_callback,
                    base_downloaded=downloaded_so_far,
                    total_override=expected_total,
                    start_time=started,
                    log_prefix=_LOG_PREFIX,
                )
                await asyncio.to_thread(_verify_sha256, dest, expected_sha)
                downloaded_so_far += part_size
                paths.append(dest)
        return paths

    async def _extract_and_register(
        self,
        *,
        game_id: str,
        meta: dict[str, Any],
        downloaded_files: list[Path],
        staging: Path,
        game_dir: Path,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        title = str(meta.get("title") or game_id)
        platforms = meta.get("platforms") or ["windows"]
        prefer_native = "linux" in platforms or "macos" in platforms
        await unpack_install(downloaded_files, game_dir, staging, progress_callback)
        exe_path = await asyncio.to_thread(
            _resolve_exe_with_hint,
            game_dir,
            exe_hint=str(meta.get("exe_hint") or ""),
            prefer_native=prefer_native,
            title=title,
        )
        self._markers.save(
            game_id,
            {
                "title": title,
                "install_path": str(game_dir),
                "exe_path": exe_path,
                "prefer_native": prefer_native,
                "installed_revision": str(meta.get("revision") or ""),
                "jp_compat": bool(meta.get("jp_compat", False)),
                "runtime": str(meta.get("runtime") or ""),
            },
        )
        return InstallResult(
            success=True,
            store=STORE_NAME,
            game_id=game_id,
            install_path=str(game_dir),
            metadata={"exe_path": exe_path, "title": title},
        )

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        local_archive: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_install_root,
        )
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="selfhosted")
        created_dir: Path | None = None
        try:
            meta = await self._resolve_meta(game_id) or {"title": game_id}
            title = str(meta.get("title") or game_id)
            async with staged_install(staging, local_archive) as local:
                if local:
                    downloaded_files = local
                else:
                    file_entries = meta.get("files") or []
                    if not file_entries:
                        raise RuntimeError(
                            f"No downloadable files found for {title}; sync library first"
                        )
                    downloaded_files = await self._download_files(
                        game_id,
                        file_entries,
                        staging=staging,
                        progress_callback=progress_callback,
                    )
                game_dir, created_dir = await prepare_archive(
                    downloaded_files,
                    target_root,
                    title,
                    game_id,
                    store=STORE_NAME,
                    label="Self-Hosted",
                    local=bool(local),
                    progress=progress_callback,
                )
                return await self._extract_and_register(
                    game_id=game_id,
                    meta=meta,
                    downloaded_files=downloaded_files,
                    staging=staging,
                    game_dir=game_dir,
                    progress_callback=progress_callback,
                )
        except asyncio.CancelledError:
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
            )

    async def cleanup_partial_download(self, game_id: str) -> None:
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="selfhosted")
        await asyncio.to_thread(shutil.rmtree, staging, True)

    async def uninstall_game(self, game_id: str) -> Result:
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)
