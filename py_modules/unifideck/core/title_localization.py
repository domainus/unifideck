"""core/title_localization.py — Canonical English title lookup via VNDB.

Resolves official and community English/romanized game titles from the public
VNDB Kana API ahead of machine translation, using strict Unicode-normalized
exact title matching so unrelated DLCs or sequels are never mis-matched.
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


def vndb_search_title(title: str) -> str:
    """Search by numbered title when the store has a variant subtitle."""
    return title.split(" 〜", 1)[0] if "乙女耀乱☆三国志演義" in title else title


def normalize_match_key(text: str) -> str:
    """Fold width/case and strip punctuation for strict title equality."""
    folded = unicodedata.normalize("NFKC", text).casefold()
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


def _english_title_entries(item: dict[str, Any]) -> list[tuple[bool, str]]:
    titles = item.get("titles")
    if not isinstance(titles, list):
        return []
    out: list[tuple[bool, str]] = []
    for entry in titles:
        if not isinstance(entry, dict) or entry.get("lang") != "en":
            continue
        raw = entry.get("title")
        if isinstance(raw, str) and raw.strip():
            out.append((bool(entry.get("official")), raw.strip()))
    return out


def pick_vndb_english_title(item: dict[str, Any]) -> str | None:
    """Choose the best localized English/Latin title from a matched VNDB item.

    Priority:
    1. Official English title (``lang == "en"`` and ``official == True``).
    2. Community/unofficial English title (``lang == "en"``).
    3. Canonical VNDB Latin ``title`` (e.g. ``Kamidori Alchemy Meister``).
    """
    en_entries = _english_title_entries(item)
    official = next((title for is_off, title in en_entries if is_off), None)
    if official:
        return official
    if en_entries:
        return en_entries[0][1]
    canonical = item.get("title")
    return canonical.strip() if isinstance(canonical, str) and canonical.strip() else None


async def lookup_vndb_title(
    session: aiohttp.ClientSession,
    query: str,
) -> str | None:
    """Return a canonical English/romanized title from VNDB for an exact match.

    Returns ``None`` on any network error, timeout, or non-exact search result
    so the caller cleanly falls back to machine translation.
    """
    query_key = normalize_match_key(query)
    if not query_key:
        return None
    payload = {
        "filters": ["search", "=", vndb_search_title(query)],
        "fields": _VNDB_FIELDS,
        "results": 3,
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
    for item in results:
        if isinstance(item, dict) and query_key in _iter_item_title_keys(item):
            return pick_vndb_english_title(item)
    return None
