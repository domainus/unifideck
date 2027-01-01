"""services/metadata_store_native.py — Store-native metadata & VNDB enrichment.

Enriches non-Steam extra-store games (DLsite, JAST USA, FANZA / DMM) from
the metadata already captured during library sync, topped up with an optional
strict-matched VNDB Kana API fallback and optional foreign-text translation
(reusing ``core/title_translator.py``).

Produces both Game Info display fields (``description``, ``developer``,
``publisher``, ``release_date``, ``genres``, ``original_title``) and Steam
Library Facet fields (``store_tags``, ``store_categories``, ``review_score``,
``review_percentage``) so Steam's native Sort & Filters work even for titles
with no Steam Store counterpart.
"""
from __future__ import annotations

import html
import logging
import re
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import aiohttp

from unifideck.core.title_localization import normalize_match_key, vndb_search_title
from unifideck.core.title_translator import (
    strip_promo_tags,
    translate_text_fields,
)
from unifideck.services.metadata_store_apis import (
    fetch_dlsite_product,
    fetch_dmm_product,
    fetch_jastusa_product,
)

if TYPE_CHECKING:
    from unifideck.core.types import Game

logger = logging.getLogger(__name__)

EXTRA_METADATA_STORES = frozenset({"dlsite", "jastusa", "dmm", "itch", "selfhosted"})
STORE_NATIVE_SCHEMA_KEY = "_store_native_v"
STORE_NATIVE_SCHEMA = 2

_VNDB_URL = "https://api.vndb.org/kana/vn"
_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_VNDB_TIMEOUT_S = 5.0

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BBCODE_SPOILER_RE = re.compile(r"\[spoiler\].*?\[/spoiler\]", re.IGNORECASE | re.DOTALL)
_BBCODE_URL_RE = re.compile(r"\[url=[^\]]+\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_BBCODE_TAG_RE = re.compile(r"\[/?[a-z]+(?:=[^\]]*)?\]", re.IGNORECASE)
_WS_RE = re.compile(r"[ \t]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_EDITION_SUFFIX_RE = re.compile(
    r"\s*(?:\(|\[|【)\s*(?:english|en|jp|japanese|uncensored|18\+|r18|steam|ver\.?[^)\]】]*)\s*(?:\)|\]|】)\s*",
    re.IGNORECASE,
)

# DLsite work_type code → human-readable genre label.
_DLSITE_WORK_TYPE_LABELS: dict[str, str] = {
    "ACN": "Action",
    "ADV": "Adventure",
    "DNV": "Visual Novel",
    "ETC": "Indie",
    "PZL": "Puzzle",
    "QIZ": "Casual",
    "RPG": "RPG",
    "SLN": "Simulation",
    "STG": "Shooter",
    "TBL": "Strategy",
    "TYP": "Casual",
}

# Genre / keyword → Steam native genre ID (Steam appdetails ``genres[].id``).
# Steam IDs: 1=Action, 2=Strategy, 3=RPG, 4=Casual, 23=Indie, 25=Adventure, 28=Simulation.
_GENRE_TO_STEAM_TAG: tuple[tuple[tuple[str, ...], tuple[int, ...]], ...] = (
    (("rpg", "role-playing", "role playing", "ロールプレイング"), (3,)),
    (("visual novel", "digital novel", "adv", "adventure", "ノベル", "アドベンチャー", "ビジュアルノベル"), (25,)),
    (("simulation", "sim", "sln", "シミュレーション", "育成", "経営"), (28,)),
    (("action", "acn", "shooter", "stg", "shooting", "アクション", "シューティング"), (1,)),
    (("strategy", "tactical", "tbl", "table", "ストラテジー", "戦略", "テーブル"), (2,)),
    (("puzzle", "pzl", "quiz", "qiz", "casual", "パズル", "クイズ", "カジュアル"), (4,)),
    (("indie", "doujin", "同人"), (23,)),
)

_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


_NATIVE_META_KEYS = (
    "maker", "developer", "publisher", "description", "short_text",
    "release_date", "work_type", "genre", "tags", "product_code",
)


def _is_fanza(game: Game) -> bool:
    return game.store == "dmm" and game.store_game_id.startswith(("doujin_", "dlsoft_", "doujin:", "dlsoft:"))


def needs_store_native_topup(game: Game, cached: Any) -> bool:
    """True when an extra-store cache entry predates store-native enrichment."""
    if game.store not in EXTRA_METADATA_STORES:
        return False
    meta = game.metadata if isinstance(game.metadata, dict) else {}
    if not any(meta.get(k) for k in _NATIVE_META_KEYS):
        return False
    if not isinstance(cached, dict) or not cached:
        return True
    if _is_fanza(game):
        retry = cached.get("_fanza_retry")
        if not isinstance(retry, (int, float)) or 0 < retry <= time.time():
            return True
    return cached.get(STORE_NATIVE_SCHEMA_KEY) != STORE_NATIVE_SCHEMA


def merge_metadata_layers(*layers: dict[str, Any]) -> dict[str, Any]:
    """Merge metadata dicts in ascending priority without clobbering with empty values."""
    merged: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            if value is None:
                continue
            if isinstance(value, (str, list, dict)) and not value:
                continue
            merged[key] = value
    return merged


def normalize_release_date(raw: Any) -> str:
    """Normalize ISO, slash, or Japanese dates to Steam's ``DD Mon, YYYY`` form."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    for pattern in (
        r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})",
        r"(\d{4})年(\d{1,2})月(\d{1,2})日",
    ):
        match = re.search(pattern, text)
        if match:
            year, month, day = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            if 1970 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
                return f"{day} {_MONTHS[month - 1]}, {year}"
    ym = re.match(r"^(\d{4})[-/](\d{1,2})$", text)
    if ym:
        year, month = int(ym.group(1)), int(ym.group(2))
        if 1970 <= year <= 2100 and 1 <= month <= 12:
            return f"1 {_MONTHS[month - 1]}, {year}"
    if re.match(r"^\d{4}$", text):
        return f"1 Jan, {text}"
    try:
        parsed = datetime.strptime(text, "%d %b, %Y").replace(tzinfo=UTC)
        return f"{parsed.day} {_MONTHS[parsed.month - 1]}, {parsed.year}"
    except ValueError:
        return text


def clean_description(raw: Any) -> str:
    """Strip HTML and VNDB BBCode from a description into clean plain text."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n\n", text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    text = _BBCODE_SPOILER_RE.sub("", text)
    text = _BBCODE_URL_RE.sub(r"\1", text)
    text = _BBCODE_TAG_RE.sub("", text)
    lines = [_WS_RE.sub(" ", line).strip() for line in text.replace("\r\n", "\n").split("\n")]
    return _MULTI_NL_RE.sub("\n\n", "\n".join(lines)).strip()


def _matched_steam_tag_ids(haystack: str) -> list[int]:
    tag_ids: list[int] = []
    for keywords, steam_ids in _GENRE_TO_STEAM_TAG:
        if any(kw in haystack for kw in keywords):
            tag_ids.extend(sid for sid in steam_ids if sid not in tag_ids)
    return tag_ids


def map_genres_to_steam_ids(
    genres: list[str],
    store: str,
    work_type: str = "",
) -> tuple[list[int], list[int]]:
    """Map store genres/work types to Steam ``(store_tags, store_categories)`` IDs."""
    tokens = [g.lower() for g in genres if isinstance(g, str)]
    if work_type:
        tokens.append(work_type.lower())
    haystack = " | ".join(tokens)

    tag_ids = _matched_steam_tag_ids(haystack)
    if store in ("dlsite", "dmm") and 23 not in tag_ids:
        tag_ids.append(23)  # Indie / Doujin
    if store == "jastusa" and not tag_ids:
        tag_ids.extend([25, 23])  # Visual Novel → Adventure + Indie

    categories = [2]  # Single-player
    if any(kw in haystack for kw in ("multiplayer", "multi-player", "co-op", "オンライン対戦")):
        categories.append(1)
    return tag_ids, categories


def vndb_rating_to_steam_review(
    rating: Any, votecount: Any,
) -> tuple[int | None, int | None]:
    """Convert VNDB 0–100 rating into ``(steam_review_score, review_percentage)``."""
    try:
        pct = round(float(rating))
        votes = int(votecount or 0)
    except (TypeError, ValueError):
        return None, None
    if votes < 5 or pct <= 0 or pct > 100:
        return None, None
    if pct >= 95:
        score = 9
    elif pct >= 80:
        score = 8
    elif pct >= 70:
        score = 7
    elif pct >= 40:
        score = 5
    else:
        score = 4
    return score, pct


def _strip_edition_suffixes(text: str) -> str:
    return _EDITION_SUFFIX_RE.sub(" ", strip_promo_tags(text)).strip()


def _norm_title_key(text: str) -> str:
    return normalize_match_key(_strip_edition_suffixes(text))


def _vndb_matches_game(entry: dict[str, Any], candidates: set[str]) -> bool:
    for field in ("alttitle", "title"):
        val = entry.get(field)
        if isinstance(val, str) and _norm_title_key(val) in candidates:
            return True
    return False


async def fetch_vndb_fallback(
    game: Game,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Query VNDB Kana API for an exact title match (strict validation)."""
    query = _strip_edition_suffixes(game.original_title or game.title)
    if not query:
        return {}
    candidates = {
        _norm_title_key(t)
        for t in (game.original_title or "", game.title)
        if t and _norm_title_key(t)
    }
    if not candidates:
        return {}
    payload = {
        "filters": ["search", "=", vndb_search_title(query)],
        "fields": "id,title,alttitle,released,description,rating,votecount,developers.name,tags.name,tags.rating,tags.spoiler",
        "results": 3,
    }
    headers = {"User-Agent": _UA, "Content-Type": "application/json"}
    try:
        data = await _post_vndb(payload, headers, session)
    except Exception as exc:
        logger.debug("[StoreNativeMeta] VNDB lookup skipped for %s: %s", game.title, exc)
        return {}
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return {}
    for item in results:
        if isinstance(item, dict) and _vndb_matches_game(item, candidates):
            return _parse_vndb_item(item)
    return {}


async def _post_vndb(
    payload: dict[str, Any],
    headers: dict[str, str],
    session: aiohttp.ClientSession | None,
) -> Any:
    timeout = aiohttp.ClientTimeout(total=_VNDB_TIMEOUT_S)
    if session is not None:
        async with session.post(_VNDB_URL, json=payload, headers=headers, timeout=timeout) as resp:
            return await resp.json(content_type=None) if resp.status == 200 else {}
    from unifideck.core.net.ssl_helpers import ssl_ctx_strict

    connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as client:
        async with client.post(_VNDB_URL, json=payload, headers=headers) as resp:
            return await resp.json(content_type=None) if resp.status == 200 else {}


def _parse_vndb_item(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    desc = clean_description(item.get("description"))
    if desc:
        out["description"] = desc
    rel = normalize_release_date(item.get("released"))
    if rel:
        out["release_date"] = rel
    raw_devs = item.get("developers")
    if isinstance(raw_devs, list):
        devs = [str(d.get("name")).strip() for d in raw_devs if isinstance(d, dict) and d.get("name")]
        if devs:
            out["developer"] = ", ".join(devs)
    raw_tags = item.get("tags")
    if isinstance(raw_tags, list):
        good_tags = [
            (float(t.get("rating") or 0.0), str(t.get("name")).strip())
            for t in raw_tags
            if isinstance(t, dict) and t.get("name") and int(t.get("spoiler") or 0) == 0
        ]
        good_tags.sort(key=lambda pair: pair[0], reverse=True)
        genres = [name for _, name in good_tags[:6]]
        if genres:
            out["genres"] = genres
    score, pct = vndb_rating_to_steam_review(item.get("rating"), item.get("votecount"))
    if score is not None and pct is not None:
        out["review_score"] = score
        out["review_percentage"] = pct
    return out


def _resolve_native_publisher(store: str, meta: dict[str, Any], developer: str) -> str:
    publisher = str(meta.get("publisher") or "").strip()
    if publisher:
        return publisher
    if store == "jastusa":
        return "JAST USA"
    if developer and store in ("dlsite", "dmm"):
        return developer
    return ""


def _extract_native_fields(game: Game) -> tuple[dict[str, Any], str]:
    meta = game.metadata if isinstance(game.metadata, dict) else {}
    developer = str(meta.get("developer") or meta.get("maker") or "").strip()
    publisher = _resolve_native_publisher(game.store, meta, developer)
    work_type = str(meta.get("work_type") or "").strip().upper()
    candidates: dict[str, Any] = {
        "developer": developer,
        "publisher": publisher,
        "release_date": normalize_release_date(meta.get("release_date")),
        "description": clean_description(meta.get("description") or meta.get("short_text")),
        "genres": _collect_native_genres(meta, work_type),
    }
    if game.original_title and game.original_title != game.title:
        candidates["original_title"] = game.original_title
    return {k: v for k, v in candidates.items() if v}, work_type


def _append_unique_strings(dst: list[str], values: Any) -> None:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return
    for item in values:
        if isinstance(item, str) and item.strip() and item.strip() not in dst:
            dst.append(item.strip())


def _collect_native_genres(meta: dict[str, Any], work_type: str) -> list[str]:
    genres: list[str] = []
    if work_type and work_type in _DLSITE_WORK_TYPE_LABELS:
        genres.append(_DLSITE_WORK_TYPE_LABELS[work_type])
    _append_unique_strings(genres, meta.get("genre"))
    _append_unique_strings(genres, meta.get("genres"))
    _append_unique_strings(genres, meta.get("tags"))
    return genres[:8]


async def _translate_native_payload(
    payload: dict[str, Any],
    config: Any,
    session: aiohttp.ClientSession | None,
) -> None:
    texts: list[str] = []
    for key in ("description", "developer", "publisher"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            texts.append(val)
    raw_genres = payload.get("genres")
    if isinstance(raw_genres, list):
        texts.extend(g for g in raw_genres if isinstance(g, str) and g.strip())
    if not texts:
        return
    translated = await translate_text_fields(texts, config, session=session)
    if not translated:
        return
    for key in ("description", "developer", "publisher"):
        val = payload.get(key)
        if isinstance(val, str) and val in translated:
            payload[key] = translated[val]
    if isinstance(raw_genres, list):
        payload["genres"] = list(dict.fromkeys(
            translated.get(g, g) for g in raw_genres if isinstance(g, str) and g.strip()
        ))


async def _fetch_store_product_api(
    game: Game,
    session: aiohttp.ClientSession | None,
) -> dict[str, Any]:
    if game.store == "dlsite":
        return await fetch_dlsite_product(
            game.store_game_id,
            clean_description=clean_description,
            normalize_release_date=normalize_release_date,
            session=session,
        )
    if game.store == "jastusa":
        meta = game.metadata if isinstance(game.metadata, dict) else {}
        code = str(meta.get("product_code") or "").strip()
        if code:
            return await fetch_jastusa_product(
                code,
                clean_description=clean_description,
                normalize_release_date=normalize_release_date,
                session=session,
            )
    return {}


async def fetch_store_native(
    game: Game,
    *,
    config: Any = None,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Build enriched Steam metadata for extra-store games (DLsite, JAST, DMM, itch)."""
    if game.store not in EXTRA_METADATA_STORES:
        return {}
    native, work_type = _extract_native_fields(game)
    if game.store in ("dlsite", "jastusa") and (
        not native.get("description") or not native.get("release_date")
    ):
        api_meta = await _fetch_store_product_api(game, session)
        native = merge_metadata_layers(native, api_meta)
    if _is_fanza(game) and native.get("genres") in (["ゲーム"], ["game"], ["Game"], ["GAME"]):
        native.pop("genres")
    needs_vndb = (
        game.store not in ("itch", "selfhosted")
        and (not native.get("description") or not native.get("release_date") or not native.get("developer"))
    )
    if needs_vndb or (game.store == "dmm" and not native.get("review_score")):
        vndb = await fetch_vndb_fallback(game, session=session)
        # Prefer store-native fields when already present; fill gaps from VNDB.
        native = merge_metadata_layers(vndb, native)
    if _is_fanza(game):
        native = await _top_up_fanza(game, native)
    await _translate_native_payload(native, config, session)

    raw_genres = native.get("genres")
    genres: list[str] = (
        [g for g in raw_genres if isinstance(g, str)]
        if isinstance(raw_genres, list)
        else []
    )
    store_tags, store_categories = map_genres_to_steam_ids(genres, game.store, work_type)
    native["store_tags"] = store_tags
    native["store_categories"] = store_categories
    native[STORE_NATIVE_SCHEMA_KEY] = STORE_NATIVE_SCHEMA
    return native


def _format_appdetails_entry(game: Game, entry: dict[str, Any]) -> dict[str, Any] | None:
    """Project a composite ``metadata[store:game_id]`` record to Steam ``AppDetailsRaw``."""
    from unifideck.core.store_urls import store_game_url

    desc = str(entry.get("description") or entry.get("summary") or "").strip()
    orig = str(game.original_title or entry.get("original_title") or "").strip()
    if orig and orig != game.title:
        prefix = f"Original title: {orig}"
        desc = f"{prefix}\n\n{desc}" if desc else prefix
    dev = str(entry.get("developer") or "").strip()
    pub = str(entry.get("publisher") or "").strip()
    rel = str(entry.get("release_date") or "").strip()
    raw_genres = entry.get("genres")
    genres = (
        [{"id": idx + 1, "description": str(g)} for idx, g in enumerate(raw_genres) if g]
        if isinstance(raw_genres, list)
        else []
    )
    if not (desc or dev or pub or rel or genres):
        return None
    return {
        "name": game.title,
        "short_description": desc,
        "detailed_description": desc,
        "developers": [dev] if dev else [],
        "publishers": [pub] if pub else [],
        "release_date": {"date": rel} if rel else {},
        "genres": genres,
        "website": store_game_url(game.store, game.store_game_id, game.title, game.metadata),
    }


def build_shortcut_appdetails_map(
    cache: Any,
    games: list[Game],
) -> dict[str, dict[str, Any]]:
    """Build ``{str(unsigned_shortcut_appid): AppDetailsRaw}`` for Desktop Steam spoofing.

    Covers shortcuts that have no real Steam Store match (e.g. DLsite, JAST USA,
    FANZA/DMM) so Desktop Steam (Millennium) and Steam-Enhanced show their
    description, developer/circle, publisher, release date, and store link.
    """
    stores = getattr(cache, "_stores", None)
    if not isinstance(stores, dict):
        return {}
    meta_store = stores.get("metadata")
    meta_data = getattr(meta_store, "_data", None)
    if not isinstance(meta_data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for game in games:
        app_id = getattr(game, "app_id", 0)
        if not isinstance(app_id, int) or not app_id:
            continue
        entry = meta_data.get(f"{game.store}:{game.store_game_id}")
        if not isinstance(entry, dict) or entry.get("_negative"):
            continue
        shaped = _format_appdetails_entry(game, entry)
        if shaped is not None:
            out[str(app_id & 0xFFFFFFFF)] = shaped
    return out


def _fanza_product(page: str) -> dict[str, Any]:
    """Use Product JSON-LD only, never navigation text or individual reviews."""
    import json

    for raw in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page, re.S | re.I):
        try:
            item = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict) and item.get("@type") == "Product":
            return item
    return {}


def _parse_fanza(page: str) -> dict[str, Any]:
    item = _fanza_product(page)
    if not item:
        return {}
    result: dict[str, Any] = {}
    # Doujin JSON-LD summarizes price and reviews. Its Open Graph field is the synopsis.
    og = re.search(r'<meta property="og:description" content="([^"]+)"', page)
    raw = og[1] if og and item.get("sku") else item.get("description")
    if desc := clean_description(raw):
        result["description"] = desc[:900]
    genre = re.search(r">ゲームジャンル</(?:dt|p)>\s*(?:</div>\s*<div[^>]*>\s*)?<(?:p|dd)\b[^>]*>([^<]+)", page)
    if genre:
        result["genres"] = [html.unescape(genre[1]).strip()]
    released = re.search(r">配信開始日</dt>\s*<dd[^>]*>([^<]+)", page)
    if released and (date := normalize_release_date(released[1])):
        result["release_date"] = date
    return {**result, **_fanza_rating(item.get("aggregateRating"))}


def _fanza_rating(rating: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(rating, dict):
        try:
            pct = float(rating["ratingValue"]) * 100 / float(rating.get("bestRating", 5))
            count = int(rating.get("ratingCount") or 0)
            score, percentage = vndb_rating_to_steam_review(pct, count)
        except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
            return result
        if 0 < pct <= 100 and count > 0:
            result["fanza_rating"] = {"stars": round(pct / 20, 1), "count": count}
        if score:
            result.update(review_score=score, review_percentage=percentage)
    return result


async def _top_up_fanza(game: Game, native: dict[str, Any]) -> dict[str, Any]:
    product = _parse_fanza(await fetch_dmm_product(game.store_game_id, game.metadata))
    native = merge_metadata_layers(product, native)
    complete = all(native.get(k) for k in ("description", "genres", "release_date", "fanza_rating"))
    # Zero is complete. Retry partial listings weekly and failed requests in six hours.
    native["_fanza_retry"] = 0 if complete else time.time() + (604800 if product else 21600)
    return native
