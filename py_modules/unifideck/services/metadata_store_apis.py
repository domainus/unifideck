"""Public product-page API fetchers for extra-store metadata descriptions.

Used by :mod:`metadata_store_native` to populate descriptions, localized
genres, release dates, publishers, and ratings when a store's library-list
endpoint omits them (e.g. DLsite Play v4 ``get_works`` and JAST USA's
owned-library listing).
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_TIMEOUT_S = 6.0
_MAX_DESC_CHARS = 900

_DLSITE_PRODUCT_URLS = (
    "https://www.dlsite.com/maniax/api/=/product.json?workno={workno}&locale=en_US",
    "https://www.dlsite.com/home/api/=/product.json?workno={workno}&locale=en_US",
)
_JAST_PRODUCT_URL = "https://app.jastusa.com/api/v2/shop/products/{code}"
_SAFE_DLSITE_ID_RE = re.compile(r"^[A-Z]{2}\d{4,12}$", re.IGNORECASE)
_SAFE_JAST_CODE_RE = re.compile(r"^[a-zA-Z0-9._-]{2,64}$")


async def _get_json(
    url: str,
    session: aiohttp.ClientSession | None,
) -> Any:
    headers = {"User-Agent": _UA, "Accept": "application/json"}
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    if session is not None:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            return await resp.json(content_type=None) if resp.status == 200 else None
    connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as client:
        async with client.get(url, headers=headers) as resp:
            return await resp.json(content_type=None) if resp.status == 200 else None


def _truncate_description(text: str, limit: int = _MAX_DESC_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("\n\n", ". ", "\n", " "):
        idx = cut.rfind(sep)
        if idx >= limit // 2:
            return cut[:idx].rstrip(" ,;:-") + ("." if sep == ". " else "…")
    return cut.rstrip() + "…"


def _sum_vote_counts(counts: dict[str, Any]) -> int:
    total = 0
    for val in counts.values():
        try:
            total += int(val or 0)
        except (TypeError, ValueError):
            continue
    return total


def _steam_score_for_pct(pct: int) -> int:
    for threshold, score in ((95, 9), (80, 8), (70, 7), (40, 5)):
        if pct >= threshold:
            return score
    return 4


def _dlsite_review_from_work(work: dict[str, Any]) -> tuple[int | None, int | None]:
    star = work.get("rate_average_star")
    counts = work.get("rate_count_detail")
    if star is None or not isinstance(counts, dict):
        return None, None
    if _sum_vote_counts(counts) < 5:
        return None, None
    try:
        # DLsite rate_average_star is on a 0–50 scale (e.g. 46 = 4.6/5.0 = 92%).
        pct = max(1, min(100, round(float(star) * 2.0)))
    except (TypeError, ValueError):
        return None, None
    return _steam_score_for_pct(pct), pct


def parse_dlsite_product(
    work: dict[str, Any],
    *,
    clean_description: Any,
    normalize_release_date: Any,
) -> dict[str, Any]:
    """Extract normalized metadata fields from a DLsite ``product.json`` object."""
    out: dict[str, Any] = {}
    desc = clean_description(work.get("intro") or work.get("intro_s"))
    if desc:
        out["description"] = _truncate_description(desc)
    dev = str(work.get("maker_name_en") or work.get("maker_name") or "").strip()
    if dev:
        out["developer"] = dev
        out["publisher"] = dev
    rel = normalize_release_date(work.get("regist_date"))
    if rel:
        out["release_date"] = rel
    raw_genres = work.get("genres")
    if isinstance(raw_genres, list):
        genres = [
            str(g.get("name")).strip()
            for g in raw_genres
            if isinstance(g, dict) and isinstance(g.get("name"), str) and g.get("name", "").strip()
        ]
        if genres:
            out["genres"] = genres[:8]
    score, pct = _dlsite_review_from_work(work)
    if score is not None and pct is not None:
        out["review_score"] = score
        out["review_percentage"] = pct
    return out


async def fetch_dlsite_product(
    work_id: str,
    *,
    clean_description: Any,
    normalize_release_date: Any,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Fetch public DLsite ``product.json`` metadata (description, genres, rating)."""
    workno = (work_id or "").strip().upper()
    if not _SAFE_DLSITE_ID_RE.match(workno):
        return {}
    for tmpl in _DLSITE_PRODUCT_URLS:
        url = tmpl.format(workno=quote(workno, safe=""))
        try:
            data = await _get_json(url, session)
        except Exception as exc:
            logger.debug("[StoreNativeMeta] DLsite product lookup failed for %s: %s", workno, exc)
            continue
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return parse_dlsite_product(
                data[0],
                clean_description=clean_description,
                normalize_release_date=normalize_release_date,
            )
    return {}


def _first_named(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    for item in items:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                return name
    return ""


def parse_jastusa_product(
    product: dict[str, Any],
    *,
    clean_description: Any,
    normalize_release_date: Any,
) -> dict[str, Any]:
    """Extract normalized metadata fields from a JAST USA shop product JSON object."""
    out: dict[str, Any] = {}
    short_desc = clean_description(product.get("shortDescription"))
    full_desc = clean_description(product.get("description"))
    if short_desc and full_desc and short_desc.lower() not in full_desc.lower():
        desc = _truncate_description(f"{short_desc}\n\n{full_desc}")
    else:
        desc = _truncate_description(full_desc or short_desc)
    if desc:
        out["description"] = desc
    rel = normalize_release_date(product.get("releaseDate"))
    if rel:
        out["release_date"] = rel
    pub = _first_named(product.get("publishers"))
    if pub:
        out["publisher"] = pub
    dev = _first_named(product.get("developers"))
    if dev:
        out["developer"] = dev
    return out


async def fetch_jastusa_product(
    product_code: str,
    *,
    clean_description: Any,
    normalize_release_date: Any,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Fetch public JAST USA product metadata (description, release date, publisher)."""
    code = (product_code or "").strip()
    if not _SAFE_JAST_CODE_RE.match(code):
        return {}
    url = _JAST_PRODUCT_URL.format(code=quote(code, safe=""))
    try:
        data = await _get_json(url, session)
    except Exception as exc:
        logger.debug("[StoreNativeMeta] JAST USA product lookup failed for %s: %s", code, exc)
        return {}
    if isinstance(data, dict):
        return parse_jastusa_product(
            data,
            clean_description=clean_description,
            normalize_release_date=normalize_release_date,
        )
    return {}


async def fetch_dmm_product(game_id: str, metadata: dict[str, Any] | None) -> str:
    """Read only the corresponding product page, using the existing FANZA session."""
    from unifideck.core.store_urls import store_game_url
    from unifideck.stores.dmm.session import DmmSessionStore
    from unifideck.stores.dmm.web_api import DmmWebApiClient

    if not re.fullmatch(r"(?:dlsoft|doujin)[:_][a-zA-Z0-9_-]{1,90}", game_id):
        return ""
    url = store_game_url("dmm", game_id, "", metadata)
    try:
        client = DmmWebApiClient(DmmSessionStore())
        async with client.create_download_session() as session:
            async with session.get(
                url, headers={"User-Agent": _UA}, timeout=aiohttp.ClientTimeout(total=_TIMEOUT_S),
                allow_redirects=False,
            ) as response:
                if response.status == 200:
                    return await response.text(errors="replace")
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
        logger.debug("FANZA metadata unavailable for %s", game_id)
    return ""
