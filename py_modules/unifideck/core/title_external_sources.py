"""core/title_external_sources.py — Multi-genre established game title lookups.

Queries Steam Store and Wikidata as general, zero-API-key companions to VNDB
so non-visual-novel titles (RPGs, action, indie, doujin, strategy) resolve to
their established localized names before machine translation. Every lookup
uses strict Unicode-normalized exact matching and reports transient transport
or rate-limit errors separately from definitive misses.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import aiohttp

from unifideck.core.title_localization import (
    TitleLookupResult,
    _clean_lookup_title,
    _target_language_codes,
    normalize_match_key,
)
from unifideck.core.title_mt_providers import has_foreign_script

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_HTTP_TIMEOUT_SECONDS = 4.0
_STEAM_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
_STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
_WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_WIKI_DISAMBIG_RE = re.compile(
    r"\s*\((?:video game|visual novel|eroge|game|series|video game series)\)\s*$",
    re.IGNORECASE,
)

_STEAM_LANG_MAP = {
    "en": "english",
    "ja": "japanese",
    "zh": "schinese",
    "zh-hans": "schinese",
    "zh-cn": "schinese",
    "zh-sg": "schinese",
    "zh-hant": "tchinese",
    "zh-tw": "tchinese",
    "zh-hk": "tchinese",
    "ko": "koreana",
    "fr": "french",
    "de": "german",
    "es": "spanish",
    "es-419": "latam",
    "es-mx": "latam",
    "pt": "brazilian",
    "pt-br": "brazilian",
    "pt-pt": "portuguese",
    "ru": "russian",
    "it": "italian",
    "pl": "polish",
    "nl": "dutch",
    "tr": "turkish",
    "th": "thai",
    "uk": "ukrainian",
    "vi": "vietnamese",
}

_GAME_ENTITY_QIDS = frozenset({
    "Q7889",      # video game
    "Q689445",    # visual novel
    "Q1047698",   # eroge
    "Q209163",    # video game expansion pack
    "Q659563",    # video game remake
    "Q16070115",  # video game edition/mod
})
_SERIES_ENTITY_QID = "Q7058673"  # video game series

_WIKIDATA_MIN_INTERVAL_S = 0.35
_WIKIDATA_429_COOLDOWN_S = 30.0
_wikidata_lock: asyncio.Lock | None = None
_wikidata_next_at = 0.0
_wikidata_cooldown_until = 0.0


def _is_english_target(target_lang: str) -> bool:
    return "en" in _target_language_codes(target_lang)


def _steam_language_for_target(target_lang: str) -> str | None:
    for code in _target_language_codes(target_lang):
        mapped = _STEAM_LANG_MAP.get(code)
        if mapped:
            return mapped
    return None


def _source_steam_locales(text: str) -> tuple[tuple[str, str], ...]:
    if _KANA_RE.search(text):
        return (("japanese", "JP"),)
    if _HANGUL_RE.search(text):
        return (("koreana", "KR"),)
    if _CYRILLIC_RE.search(text):
        return (("russian", "RU"),)
    if _THAI_RE.search(text):
        return (("thai", "TH"),)
    if _HAN_RE.search(text):
        return (("japanese", "JP"), ("schinese", "CN"))
    return ()


def _source_wiki_languages(text: str) -> tuple[str, ...]:
    if _KANA_RE.search(text):
        return ("ja",)
    if _HANGUL_RE.search(text):
        return ("ko",)
    if _CYRILLIC_RE.search(text):
        return ("ru",)
    if _THAI_RE.search(text):
        return ("th",)
    if _HAN_RE.search(text):
        return ("ja", "zh")
    return ("en",)


async def _get_json(
    session: aiohttp.ClientSession,
    url: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any] | None, int, bool]:
    headers = {"User-Agent": _UA, "Accept": "application/json"}
    timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECONDS)
    try:
        async with session.get(url, params=params, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                return None, resp.status, True
            data = await resp.json(content_type=None)
            if not isinstance(data, dict):
                return None, resp.status, True
            return data, resp.status, False
    except Exception as exc:
        logger.debug("[TitleExternal] GET %s failed: %s", url, exc)
        return None, 0, True


def _find_exact_steam_appid(items: Any, query_key: str) -> int | None:
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        appid = item.get("id")
        if isinstance(name, str) and isinstance(appid, int) and normalize_match_key(name) == query_key:
            return appid
    return None


async def _fetch_steam_localized_name(
    session: aiohttp.ClientSession,
    appid: int,
    steam_lang: str,
    target_lang: str,
) -> TitleLookupResult:
    params = {"appids": str(appid), "l": steam_lang, "filters": "basic"}
    data, _status, transient = await _get_json(session, _STEAM_APPDETAILS_URL, params)
    if transient or data is None:
        return TitleLookupResult(None, transient_error=True, source="steam")
    entry = data.get(str(appid))
    if not isinstance(entry, dict) or not entry.get("success"):
        return TitleLookupResult(None, transient_error=False, source="steam")
    app_data = entry.get("data")
    if not isinstance(app_data, dict) or app_data.get("type") != "game":
        return TitleLookupResult(None, transient_error=False, source="steam")
    raw_name = app_data.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return TitleLookupResult(None, transient_error=False, source="steam")
    name = raw_name.strip()
    if _is_english_target(target_lang) and has_foreign_script(name):
        return TitleLookupResult(None, transient_error=False, source="steam")
    return TitleLookupResult(name, transient_error=False, source="steam")


async def lookup_steam_title_result(
    session: aiohttp.ClientSession,
    query: str,
    target_lang: str = "en",
) -> TitleLookupResult:
    """Resolve an exact foreign game title via Steam Store search + appdetails."""
    if not callable(getattr(session, "get", None)):
        return TitleLookupResult(None, transient_error=False, source="steam")
    steam_lang = _steam_language_for_target(target_lang)
    search_title = _clean_lookup_title(query)
    query_key = normalize_match_key(search_title)
    locales = _source_steam_locales(search_title)
    if not steam_lang or not query_key or not locales:
        return TitleLookupResult(None, transient_error=False, source="steam")

    had_transient = False
    for src_lang, cc in locales:
        params = {"term": search_title, "l": src_lang, "cc": cc}
        data, _status, transient = await _get_json(session, _STEAM_SEARCH_URL, params)
        if transient or data is None:
            had_transient = True
            continue
        appid = _find_exact_steam_appid(data.get("items"), query_key)
        if appid is not None:
            return await _fetch_steam_localized_name(session, appid, steam_lang, target_lang)
    return TitleLookupResult(None, transient_error=had_transient, source="steam")


def _get_wikidata_lock() -> asyncio.Lock:
    global _wikidata_lock
    if _wikidata_lock is None:
        _wikidata_lock = asyncio.Lock()
    return _wikidata_lock


async def _wikidata_get(
    session: aiohttp.ClientSession,
    params: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    global _wikidata_next_at, _wikidata_cooldown_until
    if time.monotonic() < _wikidata_cooldown_until:
        return None, True
    async with _get_wikidata_lock():
        now = time.monotonic()
        if now < _wikidata_cooldown_until:
            return None, True
        wait_s = _wikidata_next_at - now
        if wait_s > 0:
            await asyncio.sleep(wait_s)
        _wikidata_next_at = time.monotonic() + _WIKIDATA_MIN_INTERVAL_S
        data, status, transient = await _get_json(session, _WIKIDATA_API_URL, params)
        if status == 429:
            _wikidata_cooldown_until = time.monotonic() + _WIKIDATA_429_COOLDOWN_S
            return None, True
        return data, transient


def _entity_p31_ids(entity: dict[str, Any]) -> set[str]:
    claims = entity.get("claims")
    raw_p31 = claims.get("P31") if isinstance(claims, dict) else None
    if not isinstance(raw_p31, list):
        return set()
    out: set[str] = set()
    for stmt in raw_p31:
        snak = stmt.get("mainsnak") if isinstance(stmt, dict) else None
        dv = snak.get("datavalue") if isinstance(snak, dict) else None
        val = dv.get("value") if isinstance(dv, dict) else None
        qid = val.get("id") if isinstance(val, dict) else None
        if isinstance(qid, str):
            out.add(qid)
    return out


def _add_value_key(entry: Any, keys: set[str]) -> None:
    val = entry.get("value") if isinstance(entry, dict) else None
    if isinstance(val, str) and (key := normalize_match_key(val)):
        keys.add(key)


def _entity_match_keys(entity: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    labels = entity.get("labels")
    if isinstance(labels, dict):
        for entry in labels.values():
            _add_value_key(entry, keys)
    aliases = entity.get("aliases")
    if isinstance(aliases, dict):
        for entries in aliases.values():
            if isinstance(entries, list):
                for entry in entries:
                    _add_value_key(entry, keys)
    return keys


def _pick_wikidata_label(entity: dict[str, Any], codes: tuple[str, ...], require_latin: bool) -> str | None:
    labels = entity.get("labels")
    if not isinstance(labels, dict):
        return None
    for code in codes:
        entry = labels.get(code)
        val = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(val, str) and val.strip():
            title = val.strip()
            if not (require_latin and has_foreign_script(title)):
                return title
    return None


def _pick_wikidata_sitelink(entity: dict[str, Any], codes: tuple[str, ...], require_latin: bool) -> str | None:
    sitelinks = entity.get("sitelinks")
    if not isinstance(sitelinks, dict):
        return None
    for code in codes:
        site = sitelinks.get(f"{code.split('-', 1)[0]}wiki")
        val = site.get("title") if isinstance(site, dict) else None
        if isinstance(val, str) and val.strip():
            cleaned = _WIKI_DISAMBIG_RE.sub("", val.strip()).strip()
            if cleaned and not (require_latin and has_foreign_script(cleaned)):
                return cleaned
    return None


def _pick_wikidata_title(entity: dict[str, Any], target_lang: str) -> str | None:
    codes = _target_language_codes(target_lang)
    require_latin = _is_english_target(target_lang)
    return (
        _pick_wikidata_label(entity, codes, require_latin)
        or _pick_wikidata_sitelink(entity, codes, require_latin)
    )


def _select_wikidata_match(
    entities: dict[str, Any],
    ordered_ids: list[str],
    query_key: str,
    target_lang: str,
) -> str | None:
    series_fallback: str | None = None
    for qid in ordered_ids:
        entity = entities.get(qid)
        if not isinstance(entity, dict):
            continue
        p31 = _entity_p31_ids(entity)
        is_game = bool(p31 & _GAME_ENTITY_QIDS)
        if not is_game and _SERIES_ENTITY_QID not in p31:
            continue
        if query_key not in _entity_match_keys(entity):
            continue
        title = _pick_wikidata_title(entity, target_lang)
        if not title:
            continue
        if is_game:
            return title
        if series_fallback is None:
            series_fallback = title
    return series_fallback


async def _fetch_wikidata_entities(
    session: aiohttp.ClientSession,
    qids: list[str],
    src_lang: str,
    target_lang: str,
) -> tuple[dict[str, Any] | None, bool]:
    codes = list(_target_language_codes(target_lang))
    langs = list(dict.fromkeys([src_lang, *codes, "ja", "en"]))
    params = {
        "action": "wbgetentities",
        "ids": "|".join(qids),
        "props": "labels|aliases|claims|sitelinks",
        "languages": "|".join(langs),
        "format": "json",
    }
    data, transient = await _wikidata_get(session, params)
    if transient or data is None:
        return None, True
    entities = data.get("entities")
    return (entities, False) if isinstance(entities, dict) else (None, True)


async def _lookup_wikidata_for_lang(
    session: aiohttp.ClientSession,
    search_title: str,
    query_key: str,
    src_lang: str,
    target_lang: str,
) -> TitleLookupResult:
    search_params = {
        "action": "wbsearchentities",
        "search": search_title,
        "language": src_lang,
        "uselang": _target_language_codes(target_lang)[0],
        "format": "json",
        "limit": 5,
    }
    data, transient = await _wikidata_get(session, search_params)
    if transient or data is None:
        return TitleLookupResult(None, transient_error=True, source="wikidata")
    raw_hits = data.get("search")
    qids = [
        item["id"] for item in (raw_hits if isinstance(raw_hits, list) else [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]
    if not qids:
        return TitleLookupResult(None, transient_error=False, source="wikidata")
    entities, ent_transient = await _fetch_wikidata_entities(session, qids, src_lang, target_lang)
    if ent_transient or entities is None:
        return TitleLookupResult(None, transient_error=True, source="wikidata")
    matched = _select_wikidata_match(entities, qids, query_key, target_lang)
    return TitleLookupResult(matched, transient_error=False, source="wikidata")


async def lookup_wikidata_title_result(
    session: aiohttp.ClientSession,
    query: str,
    target_lang: str = "en",
) -> TitleLookupResult:
    """Resolve an exact foreign video-game title via Wikidata entities."""
    if not callable(getattr(session, "get", None)):
        return TitleLookupResult(None, transient_error=False, source="wikidata")
    search_title = _clean_lookup_title(query)
    query_key = normalize_match_key(search_title)
    if not query_key:
        return TitleLookupResult(None, transient_error=False, source="wikidata")

    had_transient = False
    for src_lang in _source_wiki_languages(search_title):
        res = await _lookup_wikidata_for_lang(session, search_title, query_key, src_lang, target_lang)
        if res.title:
            return res
        had_transient = had_transient or res.transient_error
    return TitleLookupResult(None, transient_error=had_transient, source="wikidata")
