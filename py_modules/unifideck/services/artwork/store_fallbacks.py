"""Fallback and curated per-store artwork URL builders + auth headers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from unifideck.config import ConfigManager


def itch_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """itch.io's cover, for whichever capsule kinds nothing better filled."""
    cover = extras.get("cover_url")
    still = extras.get("still_cover_url")
    if isinstance(cover, str) and cover.lower().endswith(".gif") and isinstance(still, str):
        cover = still
    if not isinstance(cover, str) or not cover:
        return {}
    return {"grid": cover, "grid_l": cover}


def dlsite_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """DLsite's main/thumb artwork for games with no SteamGridDB/Steam match."""
    cover = extras.get("cover_url") or extras.get("thumb_url")
    icon = extras.get("thumb_url") or cover
    if not isinstance(cover, str) or not cover:
        return {}
    out = {"grid": cover, "grid_l": cover, "hero": cover}
    if isinstance(icon, str) and icon:
        out["icon"] = icon
    return out


def jastusa_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """JAST USA's product artwork (portrait cover, wide grid, hero background)."""
    out: dict[str, str] = {}
    cover = extras.get("cover_url")
    wide = extras.get("grid_wide_url") or cover
    banner = extras.get("banner_url") or wide
    if isinstance(cover, str) and cover:
        out["grid"] = cover
        out["icon"] = cover
    if isinstance(wide, str) and wide:
        out["grid_l"] = wide
    if isinstance(banner, str) and banner:
        out["hero"] = banner
    return out


def dmm_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """FANZA / DMM cover art for games with no SteamGridDB/Steam match."""
    cover = extras.get("cover_url")
    if not isinstance(cover, str) or not cover:
        return {}
    return {"grid": cover, "grid_l": cover, "hero": cover, "icon": cover}


def selfhosted_metadata(extras: dict[str, Any]) -> dict[str, str]:
    """Authoritative curated artwork URLs from a Self-Hosted Store catalog."""
    mapping = (
        ("cover_url", "grid"),
        ("grid_wide_url", "grid_l"),
        ("hero_url", "hero"),
        ("logo_url", "logo"),
        ("icon_url", "icon"),
    )
    out: dict[str, str] = {}
    for src, dst in mapping:
        val = extras.get(src)
        if isinstance(val, str) and val.strip():
            out[dst] = val.strip()
    return out


def selfhosted_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """Fall back to the curated cover for optional wide/hero slots when omitted."""
    cover = extras.get("cover_url")
    if not isinstance(cover, str) or not cover.strip():
        return {}
    cleaned = cover.strip()
    return {"grid": cleaned, "grid_l": cleaned, "hero": cleaned}


def romm_fallback_urls(extras: dict[str, Any]) -> dict[str, str]:
    """RomM cover & screenshot artwork for ROMs without a SteamGridDB hit."""
    out: dict[str, str] = {}
    cover = extras.get("cover_url")
    hero = extras.get("hero_url") or cover
    if isinstance(cover, str) and cover.strip():
        cleaned = cover.strip()
        out["grid"] = cleaned
        out["grid_l"] = cleaned
        out["icon"] = cleaned
    if isinstance(hero, str) and hero.strip():
        out["hero"] = hero.strip()
    return out


def fetch_store_fallback_urls(store: str, extras: dict[str, Any] | None) -> dict[str, str]:
    """Last-resort ``{kind: url}`` from the store, used after SGDB and the Steam CDN."""
    if store == "itch":
        return itch_fallback_urls(extras or {})
    if store == "dlsite":
        return dlsite_fallback_urls(extras or {})
    if store == "jastusa":
        return jastusa_fallback_urls(extras or {})
    if store == "dmm":
        return dmm_fallback_urls(extras or {})
    if store == "selfhosted":
        return selfhosted_fallback_urls(extras or {})
    if store == "romm":
        return romm_fallback_urls(extras or {})
    return {}


def store_artwork_headers(
    store: str, config: ConfigManager | None,
) -> dict[str, str] | None:
    """Return optional HTTP auth headers for store-hosted artwork endpoints."""
    if store == "selfhosted":
        from unifideck.stores.selfhosted.auth import (
            DEFAULT_CONFIG_FILE,
            load_selfhosted_artwork_headers,
        )
        cfg_file = (
            config.get("stores.selfhosted.config_file", DEFAULT_CONFIG_FILE)
            if config is not None
            else DEFAULT_CONFIG_FILE
        )
        return load_selfhosted_artwork_headers(str(cfg_file)) or None
    if store == "romm":
        from unifideck.stores.romm.auth import DEFAULT_CONFIG_FILE as ROMM_DEFAULT_CONFIG_FILE
        from unifideck.stores.romm.auth import load_romm_artwork_headers
        cfg_file = (
            config.get("stores.romm.config_file", ROMM_DEFAULT_CONFIG_FILE)
            if config is not None
            else ROMM_DEFAULT_CONFIG_FILE
        )
        return load_romm_artwork_headers(str(cfg_file)) or None
    return None
