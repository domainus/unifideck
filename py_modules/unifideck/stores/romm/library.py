"""RomM library reader — fetches platforms + paginated ROMs and overlays installs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from unifideck.core.types import Game
from unifideck.launcher.emulation.platforms import resolve_platform_spec
from unifideck.stores.shared.install_markers import (
    JsonMetaCache,
    resolve_marker_install,
)

from .api import RommApiClient, RommApiError, resolve_asset_url, rom_download_url
from .auth import RommAuth

logger = logging.getLogger(__name__)

STORE_NAME = "romm"


def _clean_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                out.append(name)
    return out


def _format_release_date(raw: Any) -> str:
    if isinstance(raw, (int, float)) and raw > 0:
        # RomM IGDB timestamps are epoch milliseconds or seconds.
        ts = raw / 1000.0 if raw > 10_000_000_000 else float(raw)
        try:
            return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return ""
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:10]
    return ""


def _pick_cover_and_hero(
    rom: dict[str, Any], server_url: str,
) -> tuple[str, str]:
    cover = ""
    for field in ("url_cover", "path_cover_large", "path_cover_small"):
        candidate = resolve_asset_url(server_url, rom.get(field))
        if candidate:
            cover = candidate
            break
    hero = ""
    screenshots = rom.get("url_screenshots")
    if isinstance(screenshots, list):
        for shot in screenshots:
            candidate = resolve_asset_url(server_url, shot)
            if candidate:
                hero = candidate
                break
    return cover, hero or cover


def _resolve_rom_download_name(rom: dict[str, Any]) -> tuple[str, bool]:
    """Return ``(file_name, is_multi_file)`` for ``/api/roms/{id}/content/{name}``."""
    files = rom.get("files")
    if isinstance(files, list) and len(files) > 1:
        base = str(rom.get("fs_name_no_ext") or rom.get("name") or rom.get("id") or "rom").strip()
        return (base if base.lower().endswith(".zip") else f"{base}.zip"), True
    fs_name = str(rom.get("fs_name") or "").strip()
    if fs_name:
        return fs_name, False
    if isinstance(files, list) and len(files) == 1 and isinstance(files[0], dict):
        first = str(files[0].get("file_name") or "").strip()
        if first:
            return first, False
    rom_id = str(rom.get("id") or "rom")
    return f"{rom_id}.zip", False


def _extract_metadatum(rom: dict[str, Any]) -> tuple[list[str], str, str]:
    meta = rom.get("metadatum")
    if not isinstance(meta, dict):
        return [], "", ""
    genres = _clean_str_list(meta.get("genres"))
    companies = _clean_str_list(meta.get("companies"))
    developer = companies[0] if companies else ""
    release = _format_release_date(meta.get("first_release_date"))
    return genres, developer, release


def _resolve_platform_fields(
    rom: dict[str, Any],
    platforms_by_id: dict[int, dict[str, Any]],
) -> tuple[int, str, str, str]:
    platform_id = int(rom.get("platform_id") or 0)
    info = platforms_by_id.get(platform_id, {})
    slug = str(rom.get("platform_slug") or info.get("slug") or "").strip()
    fs_slug = str(rom.get("platform_fs_slug") or info.get("fs_slug") or "").strip()
    name = str(
        rom.get("platform_display_name")
        or rom.get("platform_custom_name")
        or info.get("display_name")
        or info.get("name")
        or slug
        or "RomM"
    ).strip()
    return platform_id, slug, fs_slug, name


def _map_rom_entry(
    rom: dict[str, Any],
    *,
    server_url: str,
    platforms_by_id: dict[int, dict[str, Any]],
    installed: dict[str, dict[str, Any]],
) -> tuple[Game, dict[str, Any]] | None:
    rom_id_val = rom.get("id")
    title = str(rom.get("name") or rom.get("fs_name_no_ext") or "").strip()
    if rom_id_val is None or not title:
        return None
    rom_id = str(rom_id_val)
    platform_id, platform_slug, platform_fs_slug, platform_name = _resolve_platform_fields(
        rom, platforms_by_id,
    )

    spec = resolve_platform_spec(platform_slug, platform_fs_slug)
    file_name, is_multi = _resolve_rom_download_name(rom)
    size_bytes = int(rom.get("fs_size_bytes") or 0)
    cover_url, hero_url = _pick_cover_and_hero(rom, server_url)
    genres, developer, release_date = _extract_metadatum(rom)

    download_url = rom_download_url(server_url, rom_id, file_name)
    is_installed, install_path, exe_path = resolve_marker_install(installed.get(rom_id))
    tags = [platform_name] if platform_name else []
    meta: dict[str, Any] = {
        "rom_id": rom_id,
        "platform_id": platform_id,
        "platform_slug": platform_slug,
        "platform_fs_slug": platform_fs_slug,
        "platform_display_name": platform_name,
        "emulator_id": spec.emulator_id if spec else "",
        "is_emulated": bool(spec and not spec.is_pc),
        "is_pc": bool(spec and spec.is_pc),
        "fs_name": file_name,
        "is_multi_file": is_multi,
        "download_url": download_url,
        "size_bytes": size_bytes,
        "description": str(rom.get("summary") or "").strip(),
        "genres": genres,
        "developer": developer,
        "publisher": developer,
        "release_date": release_date,
        "cover_url": cover_url,
        "hero_url": hero_url,
        "tags": tags,
        "server_url": server_url,
    }
    if rom.get("ra_id"):
        meta["ra_id"] = rom["ra_id"]

    game = Game(
        app_id=0,
        store=STORE_NAME,
        store_game_id=rom_id,
        title=title,
        installed=is_installed,
        install_path=install_path,
        exe_path=exe_path,
        icon_url=cover_url or None,
        hero_url=hero_url or None,
        size_bytes=size_bytes,
        tags=tags,
        metadata=meta,
    )
    cache_entry = {
        "id": rom_id,
        "title": title,
        "platform_id": platform_id,
        "platform_slug": platform_slug,
        "platform_fs_slug": platform_fs_slug,
        "platform_display_name": platform_name,
        "fs_name": file_name,
        "is_multi_file": is_multi,
        "download_url": download_url,
        "size_bytes": size_bytes,
    }
    return game, cache_entry


class RommLibraryReader:
    """Reads the RomM catalog and overlays local install markers."""

    def __init__(
        self,
        *,
        api: RommApiClient,
        auth: RommAuth,
        installed_loader: Any,
        meta_cache_file: str = "romm_library_meta.json",
    ) -> None:
        self._api = api
        self._auth = auth
        self._installed_loader = installed_loader
        self._meta_cache = JsonMetaCache(meta_cache_file, log_tag="RommLibrary")

    def get_cached_game(self, game_id: str) -> dict[str, Any] | None:
        return self._meta_cache.get(game_id)

    async def get_library(self, *, force: bool = False) -> list[Game]:
        del force
        if not self._auth.is_authenticated():
            raise RommApiError("not_authenticated")

        headers = self._auth.auth_headers()
        platforms = await self._api.get_platforms(
            self._auth.server_url,
            auth_headers=headers,
            verify_ssl=self._auth.verify_ssl,
        )
        platforms_by_id = {
            int(p["id"]): p for p in platforms if isinstance(p.get("id"), int)
        }
        roms = await self._api.get_roms(
            self._auth.server_url,
            auth_headers=headers,
            verify_ssl=self._auth.verify_ssl,
        )
        installed: dict[str, dict[str, Any]] = self._installed_loader()

        games: list[Game] = []
        cache_entries: dict[str, dict[str, Any]] = {}
        for rom in roms:
            mapped = _map_rom_entry(
                rom,
                server_url=self._auth.server_url,
                platforms_by_id=platforms_by_id,
                installed=installed,
            )
            if mapped is None:
                continue
            game, entry = mapped
            games.append(game)
            cache_entries[game.store_game_id] = entry

        self._meta_cache.update_and_save(cache_entries)
        logger.info("[RommLibrary] %d ROM(s) resolved across %d platform(s)", len(games), len(platforms))
        return games
