"""core/title_localization.py — Established game title lookup via VNDB.

Resolves official and community localized game titles from the public VNDB
Kana API ahead of machine translation, using strict Unicode-normalized exact
title matching (with safe bundle-suffix handling) so unrelated DLCs, spin-offs,
or sequels are never mis-matched. Standard English title aliases (for example
Monmusu Quest → Monster Girl Quest) are applied cleanly after authoritative
lookups and post-translation.
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

_VNDB_URL = "https://api.vndb.org/kana/vn"
_VNDB_FIELDS = (
    "id,title,alttitle,"
    "titles.lang,titles.title,titles.latin,titles.official,titles.main"
)
_VNDB_TIMEOUT_SECONDS = 4.0
_VNDB_429_MAX_RETRY_SECONDS = 1.5
_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_PROMO_BRACKET_RE = re.compile(r"^\s*(?:【[^】]{1,48}】\s*)+")
_AWARD_SUFFIX_RE = re.compile(r"【萌えゲーアワード[^】]{0,64}】$")
_PAREN_EDITION_RE = re.compile(
    r"\s*(?:\(|\[|【)\s*(?:english|en|jp|japanese|uncensored|18\+|r18|steam|"
    r"ver\.?|patch|パッチ|廉価版|通常版|dl版|ダウンロード版|ダウンロード専用|"
    r"パッケージ版|デジタル版|復刻版|win(?:dows)?\s*\d+対応版|"
    r"初回限定版|限定版|完全版|体験版|製品版|アペンド|追加コンテンツ|特典)"
    r"[^)\]】]*(?:\)|\]|】)\s*",
    re.IGNORECASE,
)
_TRAILING_EDITION_RE = re.compile(
    r"(?:[\s\-\u2013\u2014|\uff5c]+)(?:廉価版|通常版|DL版|ダウンロード版|ダウンロード専用|"
    r"パッケージ版|デジタル版|復刻版|win(?:dows)?\s*\d+対応版|"
    r"初回限定版|限定版|完全版|体験版|製品版|アペンド|追加コンテンツ|"
    r"R18パッチ|18禁パッチ|low price edition|limited edition|complete edition)"
    r"\s*$",
    re.IGNORECASE,
)
_DISTINCT_VARIANT_PREFIX_RE = re.compile(
    r"^(?:ii|iii|iv|v|vi|vii|viii|ix|x)(?:$|[^a-z])"
    r"|^(?:外伝|gaiden|スピンオフ|spinoff|番外編|続|after|fandisc|fd|"
    r"前章|中章|後章|終章|前編|中編|後編|episode|chapter|part|vol|mv|"
    r"remake|remastered|zero|origins|paradox|2nd|3rd|another|side|extra|"
    r"append|アペンド|dlc|ost|soundtrack|デジタルサウンドトラック|"
    r"サウンドトラック|ファンディスク|mini)",
    re.IGNORECASE,
)
_PRESERVED_EDITION_RE = re.compile(r"^(plus|dx|ex)(?:$|[^a-z])", re.IGNORECASE)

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
    (
        re.compile(r"^(?:monmusu\s+quest|monster\s+girl\s+quest)\b", re.IGNORECASE),
        "Monster Girl Quest",
    ),
    (re.compile(r"^もんむす[・.\s]*くえすと", re.IGNORECASE), "Monster Girl Quest"),
    (re.compile(r"^闘神都市(?=$|[\s\d\u2160-\u2169IVX\-~〜:!\uff01])", re.IGNORECASE), "Toushin Toshi"),
    (re.compile(r"^戦国ランス(?=$|[\s\-~〜:!\uff01])", re.IGNORECASE), "Sengoku Rance"),
    (re.compile(r"^イブニクル(?=$|[\s\d\u2160-\u2169IVX\-~〜:!\uff01])", re.IGNORECASE), "Evenicle"),
    (re.compile(r"^永遠のアセリア(?=$|[\s\-~〜:!\uff01])", re.IGNORECASE), "Eien no Aselia"),
    (re.compile(r"^聖なるかな(?=$|[\s\-~〜:!\uff01])", re.IGNORECASE), "Seinarukana"),
    (re.compile(r"^大番長(?=$|[\s\-~〜:!\uff01])", re.IGNORECASE), "Daibanchou"),
    (re.compile(r"^大帝国(?=$|[\s\-~〜:!\uff01])", re.IGNORECASE), "Daiteikoku"),
)


@dataclass(frozen=True)
class TitleLookupResult:
    """Structured outcome from an established game-title lookup source."""

    title: str | None
    transient_error: bool = False
    canonical_only: bool = False
    source: str = ""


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


def _join_standardized(replacement: str, suffix: str) -> str:
    if suffix and replacement[-1].isascii() and replacement[-1].isalnum():
        if suffix[0].isascii() and suffix[0].isalnum():
            return f"{replacement} {suffix}".strip()
    return (replacement + suffix).strip()


def split_standardized_prefix(
    title: str,
    target_lang: str = "en",
) -> tuple[str, str] | None:
    """Return ``(canonical_prefix, remainder)`` when a known English alias matches."""
    if not isinstance(title, str) or not title.strip():
        return None
    if "en" not in _target_language_codes(target_lang):
        return None
    cleaned = strip_promo_tags(title)
    for pattern, replacement in _STANDARD_TITLE_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            return replacement, cleaned[match.end():]
    return None


def standardize_title(title: str, target_lang: str = "en") -> str | None:
    """Apply a known standard English game-name localization to *title*.

    Returns the rewritten title when a known alias matches, otherwise ``None``.
    Any suffix after the matched base name is preserved.
    """
    split = split_standardized_prefix(title, target_lang)
    if split is None:
        return None
    replacement, suffix = split
    return _join_standardized(replacement, suffix)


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


def _prefix_match_remainder(query_key: str, candidate_key: str) -> str | None:
    if len(candidate_key) < 4 or not query_key.startswith(candidate_key):
        return None
    remainder = query_key[len(candidate_key):]
    if not remainder or remainder[0].isdigit():
        return None
    if _DISTINCT_VARIANT_PREFIX_RE.match(remainder):
        return None
    return remainder


def _preserved_edition_tag(remainder: str | None) -> str:
    if not remainder:
        return ""
    match = _PRESERVED_EDITION_RE.match(remainder)
    return match.group(1).upper() if match else ""


def _vndb_candidates(
    results: list[Any],
    query_key: str,
) -> list[tuple[dict[str, Any], str]]:
    exact: list[tuple[dict[str, Any], str]] = []
    prefix: list[tuple[dict[str, Any], str]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        keys = _iter_item_title_keys(item)
        if query_key in keys:
            exact.append((item, ""))
            continue
        remainders = [
            rem for key in keys
            if (rem := _prefix_match_remainder(query_key, key)) is not None
        ]
        if remainders:
            shortest = min(remainders, key=len)
            prefix.append((item, _preserved_edition_tag(shortest)))
    if exact:
        return exact
    return prefix if len(prefix) == 1 else []


def pick_vndb_title_detailed(
    item: dict[str, Any],
    target_lang: str = "en",
) -> tuple[str | None, bool]:
    """Choose the best established title and whether it is a canonical-only fallback.

    Returns ``(title, canonical_only)``:
    1. Official target-language title (``canonical_only=False``).
    2. Community/unofficial target-language title (``canonical_only=False``).
    3. Canonical VNDB Latin ``title`` for English targets only (``canonical_only=True``).
    """
    codes = _target_language_codes(target_lang)
    entries = _title_entries_for_languages(item, set(codes))
    official = next((title for is_off, title in entries if is_off), None)
    if official:
        return official, False
    if entries:
        return entries[0][1], False
    if "en" not in codes:
        return None, False
    canonical = item.get("title")
    if isinstance(canonical, str) and canonical.strip():
        return canonical.strip(), True
    return None, False


def pick_vndb_title(item: dict[str, Any], target_lang: str = "en") -> str | None:
    """Choose the best established localized title from a matched VNDB item."""
    title, _canonical_only = pick_vndb_title_detailed(item, target_lang)
    return title


def pick_vndb_english_title(item: dict[str, Any]) -> str | None:
    """Backward-compatible helper for English title selection."""
    return pick_vndb_title(item, "en")


def _retry_delay_seconds(headers: Any) -> float:
    raw = headers.get("Retry-After") if headers is not None else None
    try:
        delay = float(raw) if raw is not None else 0.5
    except (TypeError, ValueError):
        delay = 0.5
    return max(0.1, min(_VNDB_429_MAX_RETRY_SECONDS, delay))


async def _post_vndb_search(
    session: aiohttp.ClientSession,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    headers = {"User-Agent": _UA, "Content-Type": "application/json"}
    timeout = aiohttp.ClientTimeout(total=_VNDB_TIMEOUT_SECONDS)
    for attempt in range(2):
        try:
            async with session.post(
                _VNDB_URL, json=payload, headers=headers, timeout=timeout,
            ) as resp:
                if resp.status == 429 and attempt == 0:
                    await asyncio.sleep(_retry_delay_seconds(getattr(resp, "headers", None)))
                    continue
                if resp.status != 200:
                    return None, True
                data = await resp.json(content_type=None)
                return (data, False) if isinstance(data, dict) else (None, True)
        except Exception as exc:
            logger.debug("[TitleLocalization] VNDB request error: %s", exc)
            return None, True
    return None, True


def _apply_edition_tag(title: str, edition_tag: str) -> str:
    if not edition_tag:
        return title
    if re.search(rf"\b{re.escape(edition_tag)}\b", title, re.IGNORECASE):
        return title
    return f"{title} {edition_tag}"


async def lookup_vndb_title_result(
    session: aiohttp.ClientSession,
    query: str,
    target_lang: str = "en",
) -> TitleLookupResult:
    """Return a structured VNDB lookup outcome, distinguishing misses from errors."""
    search_title = _clean_lookup_title(query)
    query_key = normalize_match_key(search_title)
    if not query_key:
        return TitleLookupResult(None, transient_error=False, source="vndb")
    payload = {
        "filters": ["search", "=", vndb_search_title(search_title)],
        "fields": _VNDB_FIELDS,
        "results": 5,
    }
    data, transient_error = await _post_vndb_search(session, payload)
    if transient_error or data is None:
        return TitleLookupResult(None, transient_error=True, source="vndb")

    results = data.get("results")
    if not isinstance(results, list):
        return TitleLookupResult(None, transient_error=True, source="vndb")
    for item, edition_tag in _vndb_candidates(results, query_key):
        localized, canonical_only = pick_vndb_title_detailed(item, target_lang)
        if localized:
            return TitleLookupResult(
                _apply_edition_tag(localized, edition_tag),
                transient_error=False,
                canonical_only=canonical_only,
                source="vndb",
            )
    return TitleLookupResult(None, transient_error=False, source="vndb")


async def lookup_vndb_title(
    session: aiohttp.ClientSession,
    query: str,
    target_lang: str = "en",
) -> str | None:
    """Return an established localized title from VNDB for an exact match.

    Returns ``None`` on any network error, timeout, missing translation for the
    requested language, or non-exact search result so the caller can fall back
    to secondary sources or machine translation.
    """
    result = await lookup_vndb_title_result(session, query, target_lang)
    return result.title
