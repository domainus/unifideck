"""JAST USA library reader — API v2 product catalog + install markers."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

from unifideck.core.types import Game
from unifideck.stores.shared.install_markers import (
    JsonMetaCache,
    resolve_marker_install,
)

from .api import JastUsaApiClient, JastUsaAuthError, select_translation_id
from .auth import JastUsaAuth

logger = logging.getLogger(__name__)

STORE_NAME = "jastusa"

_PATCH_CODE_RE = re.compile(
    r"(?:^|[_-])(?:r18dlc|dlc|steampatch|steam[_-]?patch|r18patch|patch)$",
    re.IGNORECASE,
)
_PATCH_TITLE_RE = re.compile(
    r"\[steam\]"
    r"|\b18\+\s*(?:[-\u2013\u2014]\s*)?(?:content\s+|patch\s+)?(?:dlc|patch)\b"
    r"|\bsteam\s+(?:18\+\s+)?(?:patch|dlc)\b"
    r"|\b(?:content|patch)\s+dlc\b"
    r"|[-\u2013\u2014]\s*(?:18\+\s*)?(?:content\s+)?dlc\b",
    re.IGNORECASE,
)
_PATCH_SLUG_RE = re.compile(
    r"(?:^|-)steam-(?:18-)?(?:patch|dlc)(?:$|-)"
    r"|(?:^|-)(?:patch|dlc)-steam(?:$|-)",
    re.IGNORECASE,
)


def _is_steam_patch_or_dlc(
    variant: dict[str, Any],
    title: str,
    product_code: str,
) -> bool:
    """Return True for Steam 18+ patches and add-on DLC entries (not standalone games)."""
    if product_code and _PATCH_CODE_RE.search(product_code.strip()):
        return True
    if title and _PATCH_TITLE_RE.search(title):
        return True
    slugs = variant.get("productUrlSlugs")
    if isinstance(slugs, dict):
        return any(
            isinstance(slug, str) and _PATCH_SLUG_RE.search(slug)
            for slug in slugs.values()
        )
    return False


def _resolve_image_url(value: Any, cdn_base: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    cleaned = value.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    if cdn_base:
        return urljoin(cdn_base.rstrip("/") + "/", cleaned.lstrip("/"))
    return ""


def _first_resolved_url(candidates: tuple[Any, ...], cdn_base: str) -> str:
    for item in candidates:
        url = _resolve_image_url(item, cdn_base)
        if url:
            return url
    return ""


def _fill_artwork_from_entry(
    out: dict[str, str], entry: dict[str, Any], cdn_base: str,
) -> None:
    raw_thumbs = entry.get("thumbnails")
    thumbs: dict[str, Any] = raw_thumbs if isinstance(raw_thumbs, dict) else {}
    slots = (
        ("cover_url", (thumbs.get("tall"), thumbs.get("tallCatalog"), entry.get("url"), entry.get("path"))),
        ("banner_url", (thumbs.get("background"), thumbs.get("main"))),
        ("grid_wide_url", (thumbs.get("main"), entry.get("thumbnailUrl"))),
    )
    for key, candidates in slots:
        if key not in out:
            resolved = _first_resolved_url(candidates, cdn_base)
            if resolved:
                out[key] = resolved


def _extract_jast_tags(variant: dict[str, Any], game_obj: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for source in (variant.get("tags"), variant.get("genres"), game_obj.get("tags"), game_obj.get("genres")):
        if not isinstance(source, list):
            continue
        for item in source:
            label = (
                item.get("name") or item.get("label") or item.get("code")
                if isinstance(item, dict)
                else item
            )
            if isinstance(label, str) and label.strip() and label.strip() not in out:
                out.append(label.strip())
    return out


def _pick_jast_slug(variant: dict[str, Any]) -> str:
    slugs = variant.get("productUrlSlugs")
    if isinstance(slugs, dict):
        for loc in ("en_US", "en", "ja"):
            val = slugs.get(loc)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in slugs.values():
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _pick_jast_text(obj: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            name = val.get("name") or val.get("en_US")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return ""


def _extract_artwork(variant: dict[str, Any]) -> dict[str, str]:
    """Extract portrait cover, hero background, and main image URLs."""
    cdn_base = str(variant.get("imageCdnUrl") or "")
    images = variant.get("productImages")
    if not isinstance(images, dict):
        return {}

    out: dict[str, str] = {}
    for entry in images.values():
        if isinstance(entry, dict):
            _fill_artwork_from_entry(out, entry, cdn_base)
    return out


class JastUsaLibraryReader:
    """Fetches owned JAST USA games and merges local install state."""

    def __init__(
        self,
        api: JastUsaApiClient,
        auth: JastUsaAuth,
        installed_loader: Any,
    ) -> None:
        self._api = api
        self._auth = auth
        self._installed_loader = installed_loader
        self._meta_cache = JsonMetaCache(
            "jastusa_library_meta.json", log_tag="JastUsaLibrary",
        )

    def get_cached_game(self, game_id: str) -> dict[str, Any] | None:
        """Return cached translation/title metadata for *game_id*."""
        return self._meta_cache.get(str(game_id))

    def save_game_size(self, game_id: str, size_bytes: int) -> None:
        """Persist a probed download size alongside cached game metadata."""
        if size_bytes <= 0:
            return
        key = str(game_id)
        existing = dict(self._meta_cache.get(key) or {"game_id": key})
        existing["size_bytes"] = int(size_bytes)
        self._meta_cache.update_and_save({key: existing})

    async def get_library(self, *, force: bool = False) -> list[Game]:
        """Fetch every owned JAST USA product and overlay install markers."""
        del force
        token = await self._auth.get_access_token()
        if not token:
            raise JastUsaAuthError("Not authenticated with JAST USA")

        try:
            products = await self._api.get_user_games(token)
        except JastUsaAuthError:
            refreshed = await self._auth.get_access_token(force_refresh=True)
            if not refreshed:
                raise
            products = await self._api.get_user_games(refreshed)

        installed_map: dict[str, dict[str, Any]] = self._installed_loader()
        games: list[Game] = []
        fresh_meta: dict[str, dict[str, Any]] = {}
        seen_ids: set[str] = set()

        for product in products:
            parsed = self._parse_product(product, installed_map)
            if parsed is None:
                continue
            game, meta_entry = parsed
            if game.store_game_id in seen_ids:
                continue
            seen_ids.add(game.store_game_id)
            prev = self._meta_cache.get(game.store_game_id)
            if prev and isinstance(prev.get("size_bytes"), int) and prev["size_bytes"] > 0:
                meta_entry["size_bytes"] = prev["size_bytes"]
            games.append(game)
            fresh_meta[game.store_game_id] = meta_entry

        self._meta_cache.update_and_save(fresh_meta)

        logger.info("[JastUsaLibrary] Synced %d game(s)", len(games))
        return games

    @staticmethod
    def _parse_product(
        product: dict[str, Any],
        installed_map: dict[str, dict[str, Any]],
    ) -> tuple[Game, dict[str, Any]] | None:
        variant = product.get("variant")
        game_obj = product.get("game")
        if not isinstance(variant, dict) or not isinstance(game_obj, dict):
            return None

        raw_game_id = variant.get("gameId")
        if raw_game_id is None:
            return None
        game_id = str(raw_game_id)
        title = str(variant.get("productName") or f"JAST Game {game_id}").strip()
        product_code = str(variant.get("productCode") or "")
        if _is_steam_patch_or_dlc(variant, title, product_code):
            return None
        translation_id = select_translation_id(game_obj.get("translations"))
        artwork = _extract_artwork(variant)

        is_installed, install_path, exe_path = resolve_marker_install(
            installed_map.get(game_id),
        )

        meta_entry = {
            "game_id": game_id,
            "title": title,
            "product_code": product_code,
            "translation_id": translation_id,
            **artwork,
        }
        game = Game(
            app_id=0,
            store=STORE_NAME,
            store_game_id=game_id,
            title=title,
            installed=is_installed,
            install_path=install_path,
            exe_path=exe_path,
            icon_url=artwork.get("grid_wide_url") or artwork.get("cover_url"),
            hero_url=artwork.get("banner_url") or artwork.get("grid_wide_url"),
            metadata={
                "product_code": product_code,
                "slug": _pick_jast_slug(variant),
                "translation_id": translation_id,
                "description": (
                    _pick_jast_text(variant, "shortDescription", "description", "summary")
                    or _pick_jast_text(game_obj, "shortDescription", "description", "summary")
                ),
                "developer": (
                    _pick_jast_text(variant, "developer", "maker", "studio")
                    or _pick_jast_text(game_obj, "developer", "maker", "studio")
                ),
                "publisher": (
                    _pick_jast_text(variant, "publisher")
                    or _pick_jast_text(game_obj, "publisher")
                    or "JAST USA"
                ),
                "release_date": (
                    _pick_jast_text(variant, "releaseDate", "release_date", "originalReleaseDate")
                    or _pick_jast_text(game_obj, "releaseDate", "release_date")
                ),
                "tags": _extract_jast_tags(variant, game_obj),
                **artwork,
            },
        )
        return game, meta_entry
