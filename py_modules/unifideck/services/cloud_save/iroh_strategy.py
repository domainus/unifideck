"""Iroh P2P cloud-save strategy — plugs into ``CloudSaveService`` for all stores."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from .iroh_client import IrohClient
from .iroh_save_paths import SaveTarget, resolve_iroh_save_target
from .strategy_base import CloudSaveStrategy, CloudUnreachableError
from .sync_record import CLOUD_NEWER, CONFLICT, fingerprint, verdict

logger = logging.getLogger(__name__)


def _matching_glob_files(directory: Path, globs: tuple[str, ...]) -> list[Path]:
    if not directory.is_dir():
        return []
    out: list[Path] = []
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        if any(fnmatch.fnmatch(entry.name, pat) for pat in globs):
            out.append(entry)
    return out


def _glob_fingerprint(directory: str, globs: tuple[str, ...]) -> str | None:
    """Deterministic SHA-256 fingerprint over only the matched save files."""
    files = _matching_glob_files(Path(directory), globs)
    if not files:
        return None
    hasher = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        hasher.update(path.name.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(len(data).to_bytes(8, "little"))
        hasher.update(data)
    return hasher.hexdigest()


def _glob_snapshot(directory: str, globs: tuple[str, ...]) -> dict[str, Any]:
    files = _matching_glob_files(Path(directory), globs)
    total = 0
    latest = 0.0
    for path in files:
        st = path.stat()
        total += st.st_size
        latest = max(latest, st.st_mtime)
    return {"file_count": len(files), "total_bytes": total, "timestamp": latest}


def _backup_glob_files(
    directory: str, globs: tuple[str, ...], store_id: str, game_id: str,
) -> None:
    """Copy matched root-save files into the standard save-backup tree."""
    files = _matching_glob_files(Path(directory), globs)
    if not files:
        return
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    dest = base / "unifideck" / "save_backups" / store_id / game_id / str(int(time.time()))
    dest.mkdir(parents=True, exist_ok=True)
    for src in files:
        shutil.copy2(src, dest / src.name)


class IrohCloudSaveStrategy(CloudSaveStrategy):
    """Peer-to-peer save sync strategy backed by ``unifideck-iroh``."""

    def __init__(
        self,
        store_id: str,
        local_save_root: str,
        iroh_client: IrohClient,
        *,
        config: Any = None,
        cache: Any = None,
        native_strategy: Any = None,
    ) -> None:
        super().__init__(local_save_root, config=config, cache=cache)
        self.store_id = store_id
        self._iroh = iroh_client
        self._native_strategy = native_strategy
        self._cached_targets: dict[str, SaveTarget] = {}

    def resolve_target(self, game_id: str) -> SaveTarget | None:
        configured = self._configured_save_dir(game_id)
        if configured:
            return SaveTarget(configured)
        cached = self._cached_targets.get(game_id)
        if cached is not None:
            return cached
        resolved = resolve_iroh_save_target(
            self.store_id,
            game_id,
            local_save_root=self.local_save_root,
            config=self.config,
            cache=self.cache,
            native_strategy=self._native_strategy,
        )
        if resolved is not None:
            self._cached_targets[game_id] = resolved
            self._cached_save_dir[game_id] = resolved.save_dir
        return resolved

    def _resolve_store_save_dir(self, game_id: str) -> str | None:
        target = self.resolve_target(game_id)
        return target.save_dir if target is not None else None

    def _local_fingerprint(self, game_id: str) -> str | None:
        target = self.resolve_target(game_id)
        if target is None:
            return None
        if target.include_globs:
            return _glob_fingerprint(target.save_dir, target.include_globs)
        return fingerprint(target.save_dir)

    async def sync_down(self, game_id: str, force: bool = False) -> bool:
        target = self.resolve_target(game_id)
        if target is None:
            logger.warning("[IrohSync] Cannot sync down: save dir unresolved for %s:%s", self.store_id, game_id)
            return False
        if not target.include_globs:
            return await super().sync_down(game_id, force=force)
        return await self._sync_down_globbed(game_id, target, force=force)

    async def _sync_down_globbed(
        self, game_id: str, target: SaveTarget, *, force: bool,
    ) -> bool:
        os.makedirs(target.save_dir, exist_ok=True)
        await asyncio.to_thread(
            _backup_glob_files, target.save_dir, target.include_globs, self.store_id, game_id,
        )
        before = await asyncio.to_thread(_glob_fingerprint, target.save_dir, target.include_globs)
        ok = await self._do_sync_down(game_id, target.save_dir, force)
        if ok:
            self._cached_cloud_info.pop(game_id, None)
            after = await asyncio.to_thread(_glob_fingerprint, target.save_dir, target.include_globs)
            if force or after != before:
                await self._record_globbed(game_id, after)
        return ok

    async def sync_up(self, game_id: str, auto: bool = False) -> bool:
        target = self.resolve_target(game_id)
        if target is None:
            logger.warning("[IrohSync] Cannot sync up: save dir unresolved for %s:%s", self.store_id, game_id)
            return False
        if not target.include_globs:
            return await super().sync_up(game_id, auto=auto)
        return await self._sync_up_globbed(game_id, target, auto=auto)

    async def _sync_up_globbed(
        self, game_id: str, target: SaveTarget, *, auto: bool,
    ) -> bool:
        from unifideck.services.cloud_save import safety

        snap = await asyncio.to_thread(_glob_snapshot, target.save_dir, target.include_globs)
        if snap["file_count"] == 0:
            raise safety.SaveConflictError(
                "no_save_files", snap, store=self.store_id, game_id=game_id, hard=True,
            )
        local_fp = await asyncio.to_thread(_glob_fingerprint, target.save_dir, target.include_globs)
        if auto:
            await self._check_globbed_conflict(game_id, local_fp, snap)
        await asyncio.to_thread(
            _backup_glob_files, target.save_dir, target.include_globs, self.store_id, game_id,
        )
        ok = await self._do_sync_up(game_id, target.save_dir, force=not auto)
        if ok:
            self._cached_cloud_info.pop(game_id, None)
            await self._record_globbed(game_id, local_fp)
        return ok

    async def _check_globbed_conflict(
        self, game_id: str, local_fp: str | None, snap: dict[str, Any],
    ) -> None:
        from unifideck.services.cloud_save import safety

        record = await asyncio.to_thread(self._records.get, self._record_key(game_id))
        if record is None:
            return
        try:
            info = await self._fetch_cloud_info(game_id)
        except Exception:
            return
        cloud_ts = float((info or {}).get("timestamp") or 0.0) or None
        if verdict(record, local_fp, cloud_ts) in (CLOUD_NEWER, CONFLICT):
            raise safety.SaveConflictError(
                "cloud_changed_since_last_sync",
                snap,
                store=self.store_id,
                game_id=game_id,
                hard=False,
            )

    async def _record_globbed(self, game_id: str, local_fp: str | None) -> None:
        cloud_ts: float | None = None
        try:
            info = await self._fetch_cloud_info(game_id)
            if info is not None:
                self._cached_cloud_info[game_id] = (time.time(), info)
                cloud_ts = float(info.get("timestamp") or 0.0) or None
        except Exception as exc:
            logger.debug("[IrohSync] cloud info after globbed sync failed: %s", exc)
        await asyncio.to_thread(self._records.put, self._record_key(game_id), local_fp, cloud_ts)

    async def _fetch_cloud_info(self, game_id: str) -> dict[str, Any] | None:
        if not self._iroh.is_active():
            return None
        try:
            return await self._iroh.get_save_info(self.store_id, game_id)
        except Exception as exc:
            raise CloudUnreachableError(str(exc)) from exc

    def _has_local_saves(self, game_id: str, local_dir: str) -> bool:
        from unifideck.services.cloud_save import safety

        target = self.resolve_target(game_id)
        if target is not None and target.include_globs:
            return int(_glob_snapshot(local_dir, target.include_globs)["file_count"]) > 0
        return bool(safety.has_save_data(local_dir))

    async def _do_sync_down(
        self, game_id: str, local_dir: str, force: bool,
    ) -> bool:
        if not self._iroh.is_active():
            return False
        if not force:
            record = await asyncio.to_thread(self._records.get, self._record_key(game_id))
            try:
                info = await self._fetch_cloud_info(game_id)
            except CloudUnreachableError:
                return False
            if not info or not info.get("has_saves"):
                return True
            has_local = await asyncio.to_thread(self._has_local_saves, game_id, local_dir)
            if has_local and record is not None:
                local_fp = await asyncio.to_thread(self._local_fingerprint, game_id)
                cloud_ts = float(info.get("timestamp") or 0.0) or None
                if verdict(record, local_fp, cloud_ts) == "local_newer":
                    logger.info(
                        "[IrohSync] skipping auto-pull for %s:%s (local saves are newer)",
                        self.store_id, game_id,
                    )
                    return True
            elif not has_local:
                logger.info(
                    "[IrohSync] no local saves for %s:%s — auto-pulling from cloud",
                    self.store_id, game_id,
                )
        res = await self._iroh.pull_save(self.store_id, game_id, local_dir)
        return bool(res.get("ok"))

    async def _do_sync_up(
        self, game_id: str, local_dir: str, *, force: bool = False,
    ) -> bool:
        del force
        if not self._iroh.is_active():
            return False
        target = self.resolve_target(game_id)
        globs = target.include_globs if target is not None else ()
        res = await self._iroh.push_save(
            self.store_id, game_id, local_dir, include_globs=globs,
        )
        return bool(res.get("ok"))
