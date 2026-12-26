"""FANZA / DMM library reader — merges Doujin, DLsoft, and DMM Game Player."""

from __future__ import annotations

import logging
from typing import Any

from unifideck.core.types import Game
from unifideck.stores.shared.install_markers import (
    JsonMetaCache,
    resolve_marker_install,
)

from .dgp_api import DgpAuthError, DmmDgpApiClient
from .session import (
    DmmSessionStore,
    make_dgp_id,
    make_dlsoft_id,
    make_doujin_id,
)
from .web_api import (
    DmmWebApiClient,
    DmmWebAuthError,
    large_dlsoft_package,
    large_doujin_cover,
    volume_mb_to_bytes,
)

logger = logging.getLogger(__name__)

STORE_NAME = "dmm"


def _extract_dlsoft_tags(item: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for entry in item.get("tagArray") or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("displayName") or entry.get("code") or "").strip()
        if label:
            tags.append(label)
    return tags


def _build_doujin_game(
    item: dict[str, Any], marker: dict[str, Any] | None,
) -> tuple[Game, dict[str, Any]] | None:
    content_id = str(item.get("contentId") or item.get("productId") or "").strip()
    if not content_id:
        return None
    game_id = make_doujin_id(content_id)
    title = str(item.get("title") or content_id).strip()
    cover = large_doujin_cover(item.get("imageSrc"))
    is_installed, install_path, exe_path = resolve_marker_install(marker)

    meta_entry = {
        "game_id": game_id,
        "floor": "doujin",
        "raw_id": content_id,
        "title": title,
        "cover_url": cover,
        "size_bytes": None,
        "revision": "",
    }
    game = Game(
        app_id=0,
        store=STORE_NAME,
        store_game_id=game_id,
        title=title,
        installed=is_installed,
        install_path=install_path,
        exe_path=exe_path,
        size_bytes=0,
        icon_url=cover or None,
        hero_url=cover or None,
        metadata={
            "floor": "doujin",
            "content_id": content_id,
            "maker": str(item.get("makerName") or ""),
            "genre": str(item.get("genre") or ""),
            "description": str(item.get("comment") or item.get("description") or "").strip(),
            "release_date": item.get("releaseDate") or item.get("registDate"),
            "sales_date": item.get("_purchased_at"),
            "tags": [
                str(t).strip() for t in (item.get("tags") or [])
                if isinstance(t, str) and t.strip()
            ],
            "cover_url": cover,
        },
    )
    return game, meta_entry


def _build_dlsoft_game(
    item: dict[str, Any], marker: dict[str, Any] | None,
) -> tuple[Game, dict[str, Any]] | None:
    product_id = str(item.get("productId") or item.get("contentId") or "").strip()
    if not product_id:
        return None
    game_id = make_dlsoft_id(product_id)
    title = str(item.get("title") or product_id).strip()
    cover = large_dlsoft_package(item.get("packageImageUrl"))
    size_bytes = volume_mb_to_bytes(item.get("_volume"))
    parent_id = str(item.get("_parent_product_id") or "")
    raw_brand = item.get("brand")
    brand: dict[str, Any] = raw_brand if isinstance(raw_brand, dict) else {}
    is_installed, install_path, exe_path = resolve_marker_install(marker)
    revision = str(item.get("deliveryBeginDate") or "").strip()

    meta_entry = {
        "game_id": game_id,
        "floor": "dlsoft",
        "raw_id": product_id,
        "parent_product_id": parent_id,
        "title": title,
        "cover_url": cover,
        "size_bytes": size_bytes,
        "revision": revision,
    }
    game = Game(
        app_id=0,
        store=STORE_NAME,
        store_game_id=game_id,
        title=title,
        installed=is_installed,
        install_path=install_path,
        exe_path=exe_path,
        size_bytes=size_bytes or 0,
        icon_url=cover or None,
        hero_url=cover or None,
        metadata={
            "floor": "dlsoft",
            "product_id": product_id,
            "parent_product_id": parent_id,
            "maker": str(brand.get("name") or ""),
            "genre": str(item.get("genre") or ""),
            "description": str(item.get("description") or item.get("comment") or "").strip(),
            "release_date": item.get("deliveryBeginDate"),
            "sales_date": item.get("_order_date") or item.get("deliveryBeginDate"),
            "tags": _extract_dlsoft_tags(item),
            "cover_url": cover,
            "revision": revision,
        },
    )
    return game, meta_entry


def _build_dgp_game(
    item: dict[str, Any], marker: dict[str, Any] | None,
) -> tuple[Game, dict[str, Any]] | None:
    product_id = str(item.get("product_id") or "").strip()
    game_type = str(item.get("type") or "").strip().upper()
    if not product_id or not game_type:
        return None
    game_id = make_dgp_id(game_type, product_id)
    title = str(item.get("title") or product_id).strip()
    cover = str(item.get("package_image_url") or "").strip()
    if cover.startswith("//"):
        cover = f"https:{cover}"
    is_installed, install_path, exe_path = resolve_marker_install(marker)

    meta_entry = {
        "game_id": game_id,
        "floor": "dgp",
        "raw_id": product_id,
        "game_type": game_type,
        "title": title,
        "cover_url": cover,
        "size_bytes": None,
        "revision": "",
    }
    game = Game(
        app_id=0,
        store=STORE_NAME,
        store_game_id=game_id,
        title=title,
        installed=is_installed,
        install_path=install_path,
        exe_path=exe_path,
        size_bytes=0,
        icon_url=cover or None,
        hero_url=cover or None,
        metadata={
            "floor": "dgp",
            "product_id": product_id,
            "game_type": game_type,
            "maker": str(item.get("maker_name") or item.get("brand_name") or "").strip(),
            "genre": str(item.get("genre") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "release_date": item.get("release_date"),
            "cover_url": cover,
            "device_auth": bool(item.get("is_device_authentication")),
        },
    )
    return game, meta_entry


class DmmLibraryReader:
    """Aggregates FANZA Doujin, FANZA DLsoft, and DMM Game Player titles."""

    def __init__(
        self,
        *,
        sessions: DmmSessionStore,
        web_api: DmmWebApiClient,
        dgp_api: DmmDgpApiClient,
        installed_loader: Any,
    ) -> None:
        self._sessions = sessions
        self._web_api = web_api
        self._dgp_api = dgp_api
        self._installed_loader = installed_loader
        self._meta_cache = JsonMetaCache(
            "dmm_library_meta.json", log_tag="DmmLibrary",
        )

    def get_cached_game(self, game_id: str) -> dict[str, Any] | None:
        return self._meta_cache.get(game_id)

    def save_game_size(self, game_id: str, size_bytes: int) -> None:
        if size_bytes <= 0:
            return
        existing = dict(self._meta_cache.get(game_id) or {"game_id": game_id})
        existing["size_bytes"] = int(size_bytes)
        self._meta_cache.update_and_save({game_id: existing})

    async def _fetch_web_items(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        doujin: list[dict[str, Any]] = []
        dlsoft: list[dict[str, Any]] = []
        web_auth_errors = 0

        try:
            doujin = await self._web_api.get_doujin_games()
        except DmmWebAuthError:
            web_auth_errors += 1
        except Exception as exc:
            logger.warning("[DmmLibrary] Doujin library fetch failed: %s", exc)

        try:
            dlsoft = await self._web_api.get_dlsoft_games()
        except DmmWebAuthError:
            web_auth_errors += 1
        except Exception as exc:
            logger.warning("[DmmLibrary] DLsoft library fetch failed: %s", exc)

        if web_auth_errors == 2:
            raise DmmWebAuthError("DMM/FANZA web session expired")
        return doujin, dlsoft

    async def _fetch_dgp_items(self) -> list[dict[str, Any]]:
        return await self._dgp_api.get_my_games()

    async def get_library(self, *, force: bool = False) -> list[Game]:
        """Fetch every owned PC game across Doujin, DLsoft, and DGP."""
        del force
        installed_map: dict[str, dict[str, Any]] = self._installed_loader()
        games: list[Game] = []
        fresh_meta: dict[str, dict[str, Any]] = {}
        auth_failures: list[Exception] = []
        attempted = 0

        if self._sessions.has_web_session():
            attempted += 1
            try:
                doujin, dlsoft = await self._fetch_web_items()
                self._append_built(
                    doujin, _build_doujin_game, installed_map, games, fresh_meta,
                )
                self._append_built(
                    dlsoft, _build_dlsoft_game, installed_map, games, fresh_meta,
                )
            except DmmWebAuthError as exc:
                auth_failures.append(exc)

        if self._sessions.has_dgp_session():
            attempted += 1
            try:
                dgp_items = await self._fetch_dgp_items()
                self._append_built(
                    dgp_items, _build_dgp_game, installed_map, games, fresh_meta,
                )
            except DgpAuthError as exc:
                logger.warning("[DmmLibrary] DGP access token expired")
                auth_failures.append(exc)
            except Exception as exc:
                logger.warning("[DmmLibrary] DGP mygames fetch failed: %s", exc)

        if attempted > 0 and len(auth_failures) == attempted:
            raise auth_failures[0]

        self._meta_cache.update_and_save(fresh_meta)
        logger.info("[DmmLibrary] Synced %d DMM/FANZA PC game(s)", len(games))
        return games

    @staticmethod
    def _append_built(
        items: list[dict[str, Any]],
        builder: Any,
        installed_map: dict[str, dict[str, Any]],
        games: list[Game],
        fresh_meta: dict[str, dict[str, Any]],
    ) -> None:
        for item in items:
            built = builder(item, None)
            if built is None:
                continue
            game, _ = built
            marker = installed_map.get(game.store_game_id)
            if marker:
                built = builder(item, marker)
                if built is None:
                    continue
            final_game, meta = built
            games.append(final_game)
            fresh_meta[final_game.store_game_id] = meta
