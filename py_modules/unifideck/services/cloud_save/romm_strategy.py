"""services/cloud_save/romm_strategy.py — Two-way cloud saves via RomM ``/api/saves``."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from unifideck.launcher.emulation.emudeck import read_emudeck_paths
from unifideck.launcher.emulation.platforms import resolve_platform_spec
from unifideck.launcher.emulation.routing import read_romm_marker
from unifideck.services.cloud_save.iroh_save_paths import SaveTarget
from unifideck.services.cloud_save.strategy_base import (
    CloudSaveStrategy,
    CloudUnreachableError,
)
from unifideck.stores.romm.api import (
    RommApiClient,
    RommApiError,
    build_auth_headers,
    resolve_asset_url,
)
from unifideck.stores.romm.auth import DEFAULT_CONFIG_FILE, load_romm_config

logger = logging.getLogger(__name__)
_LOG = "[RommSync]"

_SAVE_EXTENSIONS = frozenset({
    ".srm", ".sav", ".mcr", ".mcd", ".ps2", ".gci", ".raw", ".dsv",
    ".eep", ".fla", ".sra", ".mpk", ".brm", ".nv", ".ram", ".bin", ".zip",
})


def _parse_iso_timestamp(raw: Any) -> float:
    if not isinstance(raw, str) or not raw.strip():
        return 0.0
    try:
        cleaned = raw.strip().replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return 0.0


_GLOB_META = frozenset("*?[]{}")


def _escape_glob_literal(text: str) -> str:
    """Escape glob metacharacters so both Python ``fnmatch`` and Rust ``globset`` match literally."""
    return "".join(f"[{ch}]" if ch in _GLOB_META else ch for ch in text)


def _find_rom_save_files(save_dir: Path, rom_stem: str) -> list[Path]:
    """Locate local emulator save files belonging to *rom_stem*."""
    if not save_dir.is_dir():
        return []
    stem_low = rom_stem.lower()
    matched: list[Path] = []
    for path in save_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _SAVE_EXTENSIONS:
            continue
        name_low = path.stem.lower()
        if name_low == stem_low or name_low.startswith((f"{stem_low}.", f"{stem_low}_")):
            matched.append(path)
    return sorted(matched, key=lambda p: p.stat().st_mtime, reverse=True)


class RommCloudSaveStrategy(CloudSaveStrategy):
    """Two-way save sync with RomM's native ``/api/saves`` endpoint."""

    store_id = "romm"

    def __init__(
        self, local_save_root: str, config: Any = None, cache: Any = None,
    ) -> None:
        super().__init__(local_save_root, config, cache)
        self._api = RommApiClient()

    def _romm_cfg(self) -> dict[str, Any]:
        cfg_file = (
            self.config.get("stores.romm.config_file", DEFAULT_CONFIG_FILE)
            if self.config
            else DEFAULT_CONFIG_FILE
        )
        return load_romm_config(str(cfg_file))

    def _connection(self) -> tuple[str, dict[str, str], bool] | None:
        cfg = self._romm_cfg()
        server = str(cfg.get("server_url") or "").strip()
        if not server:
            return None
        headers = build_auth_headers(
            api_token=str(cfg.get("api_token") or ""),
            username=str(cfg.get("username") or ""),
            password=str(cfg.get("password") or ""),
        )
        return server, headers, bool(cfg.get("verify_ssl", True))

    def _resolve_store_save_dir(self, game_id: str) -> str | None:
        marker = read_romm_marker(game_id)
        if not marker or not marker.get("is_emulated"):
            return None
        spec = resolve_platform_spec(
            str(marker.get("platform_slug") or ""),
            str(marker.get("platform_fs_slug") or ""),
        )
        if spec is None or not spec.save_subdir:
            return None
        save_dir = read_emudeck_paths().saves_dir / spec.save_subdir
        save_dir.mkdir(parents=True, exist_ok=True)
        return str(save_dir)

    def resolve_target(self, game_id: str) -> SaveTarget | None:
        """Return per-ROM save dir + filename globs so iroh never packs other ROMs' saves."""
        save_dir = self._resolve_store_save_dir(game_id)
        if not save_dir:
            return None
        marker = read_romm_marker(game_id) or {}
        rom_raw = str(marker.get("exe_path") or "").strip()
        rom_stem = Path(rom_raw).stem if rom_raw else ""
        if not rom_stem:
            return None
        escaped = _escape_glob_literal(rom_stem)
        return SaveTarget(save_dir, (f"{escaped}.*", f"{escaped}_*"))

    async def _fetch_cloud_info(self, game_id: str) -> dict[str, Any] | None:
        conn = self._connection()
        if conn is None:
            return None
        server, headers, verify_ssl = conn
        try:
            saves = await self._api.get_saves(
                server, game_id, auth_headers=headers, verify_ssl=verify_ssl,
            )
        except RommApiError as exc:
            raise CloudUnreachableError(f"RomM saves unreachable: {exc}") from exc

        active = [s for s in saves if not s.get("missing_from_fs")]
        if not active:
            return {"has_saves": False, "timestamp": 0.0, "file_count": 0}
        newest = max(active, key=lambda s: _parse_iso_timestamp(s.get("updated_at") or s.get("created_at")))
        ts = _parse_iso_timestamp(newest.get("updated_at") or newest.get("created_at"))
        return {
            "has_saves": True,
            "timestamp": ts,
            "file_count": len(active),
            "latest": newest,
        }

    async def _do_sync_down(
        self, game_id: str, local_dir: str, force: bool,
    ) -> bool:
        conn = self._connection()
        if conn is None:
            return False
        server, headers, verify_ssl = conn
        info = await self._fetch_cloud_info(game_id)
        if not info or not info.get("has_saves"):
            return True
        latest = info.get("latest")
        if not isinstance(latest, dict):
            return True
        dl_path = str(latest.get("download_path") or "").strip()
        file_name = Path(str(latest.get("file_name") or "")).name.strip()
        if not dl_path or not file_name:
            return True

        dest = Path(local_dir) / file_name
        remote_ts = float(info.get("timestamp") or 0.0)
        if not force and dest.is_file() and dest.stat().st_mtime >= remote_ts:
            logger.debug("%s Local save %s is already up to date", _LOG, dest.name)
            return True

        url = resolve_asset_url(server, dl_path)
        await self._api.download_to_file(
            url, dest, auth_headers=headers, verify_ssl=verify_ssl,
        )
        logger.info("%s Pulled RomM save %s -> %s", _LOG, file_name, dest)
        return True

    async def _do_sync_up(self, game_id: str, local_dir: str, *, force: bool = False) -> bool:
        del force
        conn = self._connection()
        if conn is None:
            return False
        server, headers, verify_ssl = conn
        marker = read_romm_marker(game_id) or {}
        rom_raw = str(marker.get("exe_path") or "")
        emulator = str(marker.get("emulator_id") or "retroarch")
        rom_stem = Path(rom_raw).stem if rom_raw else game_id
        candidates = _find_rom_save_files(Path(local_dir), rom_stem)
        if not candidates:
            logger.debug("%s No matching local save files for %s in %s", _LOG, rom_stem, local_dir)
            return True
        newest_local = candidates[0]
        await self._api.upload_save(
            server,
            game_id,
            newest_local,
            emulator=emulator,
            auth_headers=headers,
            verify_ssl=verify_ssl,
        )
        logger.info("%s Pushed local save %s to RomM rom=%s", _LOG, newest_local.name, game_id)
        return True
