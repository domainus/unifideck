"""Self-Hosted Store library reader — fetches validated catalog + install overlay."""

from __future__ import annotations

import logging
from typing import Any

from unifideck.core.types import Game
from unifideck.stores.shared.install_markers import (
    JsonMetaCache,
    resolve_marker_install,
)

from .api import SelfHostedApiClient, SelfHostedApiError
from .auth import SelfHostedAuth

logger = logging.getLogger(__name__)

STORE_NAME = "selfhosted"


def _artwork_urls(item: dict[str, Any]) -> dict[str, str]:
    raw = item.get("artwork")
    if not isinstance(raw, dict):
        return {}
    mapping = {
        "cover": "cover_url",
        "grid_wide": "grid_wide_url",
        "hero": "hero_url",
        "logo": "logo_url",
        "icon": "icon_url",
    }
    out: dict[str, str] = {}
    for src, dst in mapping.items():
        val = raw.get(src)
        if isinstance(val, str) and val.strip():
            out[dst] = val.strip()
    return out


def _normalize_files(item: dict[str, Any]) -> list[dict[str, Any]]:
    raw = item.get("files")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        url = str(entry.get("url") or "").strip()
        if not name or not url:
            continue
        out.append(
            {
                "name": name,
                "url": url,
                "size": int(entry.get("size") or 0),
                "sha256": str(entry.get("sha256") or "").strip(),
            }
        )
    return out


def _clean_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    return [item.strip() for item in val if isinstance(item, str) and item.strip()]


def _build_item_meta(
    item: dict[str, Any],
    art: dict[str, str],
    files: list[dict[str, Any]],
    total_size: int,
    original_title: str,
) -> dict[str, Any]:
    platforms = _clean_str_list(item.get("platforms")) or ["windows"]
    meta: dict[str, Any] = {
        "description": str(item.get("description") or "").strip(),
        "developer": str(item.get("developer") or "").strip(),
        "publisher": str(item.get("publisher") or "").strip(),
        "release_date": str(item.get("release_date") or "").strip(),
        "genres": _clean_str_list(item.get("genres")),
        "tags": _clean_str_list(item.get("tags")),
        "version": str(item.get("version") or "").strip(),
        "homepage": str(item.get("homepage") or "").strip(),
        "platforms": platforms,
        "exe_hint": str(item.get("exe_hint") or "").strip(),
        "runtime": str(item.get("runtime") or "").strip(),
        "jp_compat": bool(item.get("jp_compat", False)),
        "revision": str(item.get("revision") or "").strip(),
        "size_bytes": total_size,
        "files": files,
        **art,
    }
    if original_title:
        meta["original_title"] = original_title
    return meta


def _map_catalog_item(
    item: dict[str, Any],
    installed: dict[str, dict[str, Any]],
) -> tuple[Game, dict[str, Any]] | None:
    game_id = str(item.get("id") or "").strip()
    title = str(item.get("title") or "").strip()
    if not game_id or not title:
        return None

    art = _artwork_urls(item)
    files = _normalize_files(item)
    total_size = int(item.get("total_size") or sum(f["size"] for f in files))
    original_title = str(item.get("original_title") or "").strip()
    meta = _build_item_meta(item, art, files, total_size, original_title)

    is_installed, install_path, exe_path = resolve_marker_install(installed.get(game_id))
    game = Game(
        app_id=0,
        store=STORE_NAME,
        store_game_id=game_id,
        title=title,
        original_title=original_title or None,
        installed=is_installed,
        install_path=install_path,
        exe_path=exe_path,
        icon_url=art.get("cover_url"),
        hero_url=art.get("hero_url") or art.get("grid_wide_url"),
        size_bytes=total_size,
        metadata=meta,
    )
    cache_entry = {
        "id": game_id,
        "title": title,
        "files": files,
        "size_bytes": total_size,
        "revision": meta["revision"],
        "exe_hint": meta["exe_hint"],
        "runtime": meta["runtime"],
        "jp_compat": meta["jp_compat"],
        "platforms": meta["platforms"],
    }
    return game, cache_entry


class SelfHostedLibraryReader:
    """Reads the self-hosted catalog and overlays local install markers."""

    def __init__(
        self,
        *,
        api: SelfHostedApiClient,
        auth: SelfHostedAuth,
        installed_loader: Any,
        meta_cache_file: str = "selfhosted_library_meta.json",
    ) -> None:
        self._meta_cache = JsonMetaCache(
            meta_cache_file, log_tag="SelfHostedLibrary",
        )
        self._api = api
        self._auth = auth
        self._installed_loader = installed_loader

    def get_cached_game(self, game_id: str) -> dict[str, Any] | None:
        return self._meta_cache.get(game_id)

    async def get_library(self, *, force: bool = False) -> list[Game]:
        del force
        if not self._auth.is_authenticated():
            raise SelfHostedApiError("not_authenticated")

        payload = await self._api.get_catalog(
            self._auth.server_url,
            api_token=self._auth.api_token,
            verify_ssl=self._auth.verify_ssl,
        )
        installed: dict[str, dict[str, Any]] = self._installed_loader()
        games: list[Game] = []
        cache_entries: dict[str, dict[str, Any]] = {}
        for item in payload.get("games", []):
            if not isinstance(item, dict):
                continue
            mapped = _map_catalog_item(item, installed)
            if mapped is None:
                continue
            game, cache_entry = mapped
            games.append(game)
            cache_entries[game.store_game_id] = cache_entry

        self._meta_cache.update_and_save(cache_entries)
        logger.info("[SelfHostedLibrary] %d game(s) resolved", len(games))
        return games
