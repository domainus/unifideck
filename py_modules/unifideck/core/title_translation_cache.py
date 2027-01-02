"""core/title_translation_cache.py — Persistent cache for localized titles.

The cache records two layers for every translated title:
- ``loc:<lang>:<title>`` — an established localized title (VNDB, Steam Store,
  Wikidata, or standard alias) when one exists.
- ``<provider>:<lang>:<title>`` — the machine translation fallback.

``loc_checked:<lang>:<title>`` marks a fallback whose authoritative lookups
definitively missed, so legacy machine-only entries and transient network or
rate-limit failures are retried while true misses stay cached.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from unifideck.config.config_persistence import atomic_write_json, load_json_layer
from unifideck.utils.paths import get_games_map_path

logger = logging.getLogger(__name__)

_CACHE_FILENAME = "title_translation_cache.json"
_LOC_MISS_SENTINEL = "__mt__"
# Bump when title localization improves so checked fallbacks retry once.
_LOC_CHECKED_VALUE = "4"


def _cache_path(config: Any) -> Path:
    return Path(get_games_map_path(config)).parent / _CACHE_FILENAME


def _load_cache(path: Path) -> dict[str, str]:
    raw = load_json_layer(path)
    return {
        str(k): str(v)
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }


def _save_cache(path: Path, cache: dict[str, str]) -> None:
    try:
        atomic_write_json(path, cache)
    except OSError as exc:
        logger.warning("[TitleTranslator] failed to save cache: %s", exc)


def _loc_key(target_lang: str, cleaned: str) -> str:
    return f"loc:{target_lang}:{cleaned}"


def _checked_key(target_lang: str, cleaned: str) -> str:
    return f"loc_checked:{target_lang}:{cleaned}"


def _machine_key(provider: str, target_lang: str, cleaned: str) -> str:
    return f"{provider}:{target_lang}:{cleaned}"


def _has_cached_title(
    cache: dict[str, str],
    provider: str,
    target_lang: str,
    cleaned: str,
) -> bool:
    return (
        _loc_key(target_lang, cleaned) in cache
        or _machine_key(provider, target_lang, cleaned) in cache
    )


def _lookup_cached_title(
    cache: dict[str, str],
    provider: str,
    target_lang: str,
    cleaned: str,
) -> str | None:
    loc = cache.get(_loc_key(target_lang, cleaned))
    if loc and loc != _LOC_MISS_SENTINEL:
        return loc
    if loc == _LOC_MISS_SENTINEL and cache.get(_checked_key(target_lang, cleaned)) == _LOC_CHECKED_VALUE:
        return cache.get(_machine_key(provider, target_lang, cleaned))
    return None


def _record_title_translation(
    cache: dict[str, str],
    provider: str,
    target_lang: str,
    cleaned: str,
    translated: str,
    *,
    established: bool,
    transient_error: bool = False,
) -> None:
    cache[_machine_key(provider, target_lang, cleaned)] = translated
    if established:
        cache[_loc_key(target_lang, cleaned)] = translated
        cache.pop(_checked_key(target_lang, cleaned), None)
        return
    if transient_error:
        # Keep the machine translation usable immediately, but leave the entry
        # unchecked so authoritative sources retry on the next sync or boot.
        if cache.get(_loc_key(target_lang, cleaned)) in (None, _LOC_MISS_SENTINEL):
            cache[_loc_key(target_lang, cleaned)] = _LOC_MISS_SENTINEL
        cache.pop(_checked_key(target_lang, cleaned), None)
        return
    cache[_loc_key(target_lang, cleaned)] = _LOC_MISS_SENTINEL
    cache[_checked_key(target_lang, cleaned)] = _LOC_CHECKED_VALUE
