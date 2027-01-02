"""core/title_localization.py — Established game title lookup via VNDB.

Resolves official and community localized game titles from the public VNDB
Kana API ahead of machine translation, using strict Unicode-normalized exact
title matching so unrelated DLCs or sequels are never mis-matched. Standard
English title aliases (for example Monmusu Quest → Monster Girl Quest) are
applied after VNDB and before machine translation.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

_VNDB_URL = "https://api.vndb.org/kana/vn"
_VNDB_FIELDS = (
    "id,title,alttitle,"
    "titles.lang,titles.title,titles.latin,titles.official,titles.main"
)
_VNDB_TIMEOUT_SECONDS = 4.0
_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_PROMO_BRACKET_RE = re.compile(r"^\s*(?:【[^】]{1,48}】\s*)+")
_AWARD_SUFFIX_RE = re.compile(r"【萌えゲーアワード[^】]{0,64}】$")
_PAREN_EDITION_RE = re.compile(
    r"\s*(?:\(|\[|【)\s*(?:english|en|jp|japanese|uncensored|18\+|r18|steam|"
    r"ver\.?|patch|パッチ|廉価版|通常版|dl版|ダウンロード版|パッケージ版|"
    r"初回限定版|限定版|完全版|体験版|製品版|アペンド|追加コンテンツ|特典)"
    r"[^)\]】]*(?:\)|\]|】)\s*",
    re.IGNORECASE,
)
_TRAILING_EDITION_RE = re.compile(
    r"(?:[\s\-\u2013\u2014|\uff5c]+)(?:廉価版|通常版|DL版|ダウンロード版|パッケージ版|"
    r"初回限定版|限定版|完全版|体験版|製品版|アペンド|追加コンテンツ|"
    r"R18パッチ|18禁パッチ|low price edition|limited edition|complete edition)"
    r"\s*$",
    re.IGNORECASE,
)

# Japanese stores often use ASCII hyphens where VNDB keeps the katakana
# prolonged-sound mark (and vice versa). Fold all dash punctuation before
# punctuation removal so those titles compare as equal.
_DASH_TRANSLATION = str.maketrans(dict.fromkeys(
    "\u30fc\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d", "-",
))
_LANG_ALIASES = {
    "zh": "zh-hans",
    "zh-cn": "zh-hans",
    "zh-sg": "zh-hans",
    "zh-hans": "zh-hans",
    "zh-tw": "zh-hant",
    "zh-hk": "zh-hant",
    "zh-mo": "zh-hant",
    "zh-hant": "zh-hant",
    "pt": "pt-br",
    "pt-pt": "pt-br",
}
_STANDARD_TITLE_PATTERNS = (
    (re.compile(r"^(?:monmusu\s+quest|monster\s+girl\s+quest)\b", re.IGNORECASE),
     "Monster Girl Quest"),
    (re.compile(r"^もんむす[・.\s]*くえすと", re.IGNORECASE), "Monster Girl Quest"),
)


def strip_promo_tags(title: str) -> str:
    """Remove leading store promotions and trailing award notices when a title remains."""
    cleaned = _PROMO_BRACKET_RE.sub("", title).strip()
    cleaned = _AWARD_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned if cleaned else title.strip()


def _clean_lookup_title(title: str) -> str:
    cleaned = strip_promo_tags(title)
    cleaned = _PAREN_EDITION_RE.sub(" ", cleaned).strip()
    cleaned = _TRAILING_EDITION_RE.sub("", cleaned).strip()
    return cleaned or title.strip()


def vndb_search_title(title: str) -> str:
    """Search by numbered title when the store has a variant subtitle."""
    return title.split(" 〜", 1)[0] if "乙女耀乱☆三国志演義" in title else title


def normalize_match_key(text: str) -> str:
    """Fold width, case, and dash variants, then strip punctuation for strict equality."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_DASH_TRANSLATION)
    # FANZA and VNDB use different kanji for the same Koihime subtitle.
    return _NON_WORD_RE.sub("", folded).replace("乙女耀乱三国志演義", "乙女艶乱三国志演義")


def _raw_item_titles(item: dict[str, Any]) -> list[str]:
    values: list[str] = [
        v for f in ("alttitle", "title")
        if isinstance((v := item.get(f)), str) and v.strip()
    ]
    titles = item.get("titles")
    if not isinstance(titles, list):
        return values
    for entry in titles:
        if isinstance(entry, dict):
            values.extend(
                v for f in ("title", "latin")
                if isinstance((v := entry.get(f)), str) and v.strip()
            )
    return values


def _iter_item_title_keys(item: dict[str, Any]) -> set[str]:
    return {k for raw in _raw_item_titles(item) if (k := normalize_match_key(raw))}


def _target_language_codes(target_lang: str) -> tuple[str, ...]:
    raw = (target_lang or "en").strip().lower().replace("_", "-") or "en"
    primary = raw.split("-", 1)[0]
    ordered = (
        raw,
        _LANG_ALIASES.get(raw),
        primary,
        _LANG_ALIASES.get(primary),
    )
    codes: list[str] = []
    for code in ordered:
        if code and code not in codes:
            codes.append(code)
    return tuple(codes)


def standardize_title(title: str, target_lang: str = "en") -> str | None:
    """Apply a known standard English game-name localization to *title*.

    Returns the rewritten title when a known alias matches, otherwise ``None``.
    Any suffix after the matched base name is preserved.
    """
    if not isinstance(title, str) or not title.strip():
        return None
    if "en" not in _target_language_codes(target_lang):
        return None
    cleaned = strip_promo_tags(title)
    for pattern, replacement in _STANDARD_TITLE_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            return (replacement + cleaned[match.end():]).strip()
    return None


def _title_entries_for_languages(
    item: dict[str, Any],
    target_codes: set[str],
) -> list[tuple[bool, str]]:
    titles = item.get("titles")
    if not isinstance(titles, list):
        return []
    out: list[tuple[bool, str]] = []
    for entry in titles:
        if not isinstance(entry, dict):
            continue
        lang = entry.get("lang")
        if not isinstance(lang, str):
            continue
        normalized = lang.strip().lower().replace("_", "-")
        if normalized not in target_codes:
            continue
        raw = entry.get("title")
        if isinstance(raw, str) and raw.strip():
            out.append((bool(entry.get("official")), raw.strip()))
    return out


def _english_title_entries(item: dict[str, Any]) -> list[tuple[bool, str]]:
    return _title_entries_for_languages(item, {"en"})


def _prefix_match_allowed(query_key: str, candidate_key: str) -> bool:
    if len(candidate_key) < 4 or not query_key.startswith(candidate_key):
        return False
    remainder = query_key[len(candidate_key):]
    return bool(remainder) and not remainder[0].isdigit()


def _vndb_candidates(results: list[Any], query_key: str) -> list[dict[str, Any]]:
    exact: list[dict[str, Any]] = []
    prefix: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        keys = _iter_item_title_keys(item)
        if query_key in keys:
            exact.append(item)
        elif any(_prefix_match_allowed(query_key, key) for key in keys):
            prefix.append(item)
    if exact:
        return exact
    return prefix if len(prefix) == 1 else []


def pick_vndb_title(item: dict[str, Any], target_lang: str = "en") -> str | None:
    """Choose the best established localized title from a matched VNDB item.

    Priority:
    1. Official target-language title (``titles.official == True``).
    2. Community/unofficial target-language title.
    3. Canonical VNDB Latin ``title`` for English targets only.
    """
    codes = _target_language_codes(target_lang)
    entries = _title_entries_for_languages(item, set(codes))
    official = next((title for is_off, title in entries if is_off), None)
    if official:
        return official
    if entries:
        return entries[0][1]
    if "en" not in codes:
        return None
    canonical = item.get("title")
    return canonical.strip() if isinstance(canonical, str) and canonical.strip() else None


def pick_vndb_english_title(item: dict[str, Any]) -> str | None:
    """Backward-compatible helper for English title selection."""
    return pick_vndb_title(item, "en")


async def lookup_vndb_title(
    session: aiohttp.ClientSession,
    query: str,
    target_lang: str = "en",
) -> str | None:
    """Return an established localized title from VNDB for an exact match.

    Returns ``None`` on any network error, timeout, missing translation for the
    requested language, or non-exact search result so the caller can fall back
    to machine translation.
    """
    search_title = _clean_lookup_title(query)
    query_key = normalize_match_key(search_title)
    if not query_key:
        return None
    payload = {
        "filters": ["search", "=", vndb_search_title(search_title)],
        "fields": _VNDB_FIELDS,
        "results": 5,
    }
    headers = {"User-Agent": _UA, "Content-Type": "application/json"}
    timeout = aiohttp.ClientTimeout(total=_VNDB_TIMEOUT_SECONDS)
    try:
        async with session.post(
            _VNDB_URL, json=payload, headers=headers, timeout=timeout,
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
    except Exception as exc:
        logger.debug("[TitleLocalization] VNDB lookup skipped for %r: %s", query, exc)
        return None

    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return None
    for item in _vndb_candidates(results, query_key):
        localized = pick_vndb_title(item, target_lang)
        if localized:
            return localized
    return None
