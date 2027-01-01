"""Unit tests for DLsite, JAST USA, and FANZA/DMM Steam metadata enrichment."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from unifideck.core.store_urls import store_game_url
from unifideck.core.types import Game
from unifideck.rpc.mixins._library_facets import build_enrichment_map
from unifideck.rpc.mixins._metadata_display import build_game_from_info, build_payload
from unifideck.services.metadata_completeness import has_complete_metadata
from unifideck.services.metadata_service import MetadataService
from unifideck.services.metadata_store_native import (
    STORE_NATIVE_SCHEMA,
    STORE_NATIVE_SCHEMA_KEY,
    clean_description,
    fetch_store_native,
    map_genres_to_steam_ids,
    merge_metadata_layers,
    normalize_release_date,
    vndb_rating_to_steam_review,
)
from unifideck.stores.dlsite.library import DlsiteLibraryReader
from unifideck.stores.dmm.library import _build_dlsoft_game, _build_doujin_game
from unifideck.stores.jastusa.library import JastUsaLibraryReader


class _MemStore:
    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = dict(data or {})


class _MemCache:
    def __init__(self, initial: dict[str, dict[str, Any]] | None = None) -> None:
        self._stores: dict[str, _MemStore] = {
            ns: _MemStore(vals) for ns, vals in (initial or {}).items()
        }

    def get(self, namespace: str, key: str) -> Any:
        store = self._stores.get(namespace)
        return store._data.get(key) if store else None

    def set(self, namespace: str, key: str, value: Any, *, flush: bool = True) -> None:
        del flush
        self._stores.setdefault(namespace, _MemStore())._data[key] = value


def test_normalize_release_date_and_clean_description() -> None:
    assert normalize_release_date("2024-03-15") == "15 Mar, 2024"
    assert normalize_release_date("2024/11/05") == "5 Nov, 2024"
    assert normalize_release_date("2023年7月2日") == "2 Jul, 2023"
    assert normalize_release_date("2022-08") == "1 Aug, 2022"
    assert normalize_release_date("2021") == "1 Jan, 2021"

    cleaned = clean_description(
        "<p>Hero [b]explores[/b] the [url=https://ex.com]forest[/url]."
        "[spoiler]Secret ending[/spoiler]<br>Second line.</p>",
    )
    assert cleaned == "Hero explores the forest.\nSecond line."


def test_map_genres_to_steam_ids_and_vndb_review_scale() -> None:
    tags, cats = map_genres_to_steam_ids(["RPG", "Fantasy"], "dlsite", "RPG")
    assert 3 in tags  # RPG
    assert 23 in tags  # Indie
    assert cats == [2]  # Single-player

    jast_tags, jast_cats = map_genres_to_steam_ids([], "jastusa")
    assert 25 in jast_tags  # Adventure / VN
    assert jast_cats == [2]

    assert vndb_rating_to_steam_review(86.4, 250) == (8, 86)
    assert vndb_rating_to_steam_review(96.0, 20) == (9, 96)
    assert vndb_rating_to_steam_review(90.0, 2) == (None, None)


def test_store_game_url_builds_direct_product_links() -> None:
    assert (
        store_game_url("dlsite", "RJ259845", "Red Hood's Woods")
        == "https://www.dlsite.com/home/work/=/product_id/RJ259845.html"
    )
    assert (
        store_game_url("dmm", "doujin:d_123456", "Doujin Title")
        == "https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_123456/"
    )
    assert (
        store_game_url("dmm", "dlsoft:abc_001", "DLsoft Title")
        == "https://dlsoft.dmm.co.jp/detail/abc_001/"
    )
    assert (
        store_game_url(
            "jastusa", "79", "STEINS;GATE",
            {"product_code": "jast-01", "slug": "steins-gate"},
        )
        == "https://jastusa.com/games/jast-01/steins-gate"
    )


def test_extra_store_library_builders_capture_metadata() -> None:
    dlsite_game, _ = DlsiteLibraryReader._build_game(
        {
            "workno": "RJ259845",
            "name": {"ja_JP": "赤ずきんの森"},
            "maker": {"name": {"ja_JP": "サークル森"}},
            "intro": {"ja_JP": "森を冒険するRPG"},
            "work_type": "RPG",
            "regist_date": "2023-05-01",
            "tags": [{"name": "ファンタジー"}],
        },
        "RJ259845",
        None,
        None,
    )
    assert dlsite_game.metadata["description"] == "森を冒険するRPG"
    assert dlsite_game.metadata["release_date"] == "2023-05-01"
    assert dlsite_game.metadata["maker"] == "サークル森"

    jast_parsed = JastUsaLibraryReader._parse_product(
        {
            "game": {"translations": {"en_US": {"id": 10}}},
            "variant": {
                "gameId": 79,
                "productCode": "steins-gate",
                "productName": "STEINS;GATE",
                "productUrlSlugs": {"en_US": "steins-gate-pc"},
                "shortDescription": "<p>Time travel sci-fi VN.</p>",
                "developer": "5pb. / Nitroplus",
                "releaseDate": "2014-03-31",
                "tags": [{"name": "Visual Novel"}, {"name": "Sci-Fi"}],
            },
        },
        {},
    )
    assert jast_parsed is not None
    jast_game, _ = jast_parsed
    assert jast_game.metadata["developer"] == "5pb. / Nitroplus"
    assert jast_game.metadata["publisher"] == "JAST USA"
    assert jast_game.metadata["slug"] == "steins-gate-pc"
    assert jast_game.metadata["tags"] == ["Visual Novel", "Sci-Fi"]

    doujin_built = _build_doujin_game(
        {
            "contentId": "d_999",
            "title": "テスト作品",
            "makerName": "同人サークル",
            "genre": "RPG",
            "comment": "説明文テスト",
            "releaseDate": "2024/01/20",
        },
        None,
    )
    assert doujin_built is not None
    assert doujin_built[0].metadata["description"] == "説明文テスト"
    assert doujin_built[0].metadata["release_date"] == "2024/01/20"

    dlsoft_built = _build_dlsoft_game(
        {
            "productId": "soft_1",
            "title": "ソフト作品",
            "brand": {"name": "テストブランド"},
            "deliveryBeginDate": "2024-06-10",
            "description": "詳細テキスト",
            "tagArray": [{"displayName": "ADV"}],
        },
        None,
    )
    assert dlsoft_built is not None
    assert dlsoft_built[0].metadata["description"] == "詳細テキスト"


@pytest.mark.asyncio
async def test_fetch_store_native_translates_and_uses_vndb_fallback() -> None:
    game = Game(
        app_id=2147483700,
        store="dlsite",
        store_game_id="RJ259845",
        title="Red Hood's Woods",
        original_title="赤ずきんの森",
        metadata={
            "maker": "サークル森",
            "work_type": "RPG",
            "release_date": "2023-05-01",
            "tags": ["ファンタジー"],
        },
    )

    vndb_hit = {
        "description": "A dark fairy-tale RPG set in the woods.",
        "review_score": 8,
        "review_percentage": 88,
    }
    translations = {
        "サークル森": "Circle Forest",
        "ファンタジー": "Fantasy",
    }

    with (
        patch(
            "unifideck.services.metadata_store_native._fetch_store_product_api",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "unifideck.services.metadata_store_native.fetch_vndb_fallback",
            new=AsyncMock(return_value=vndb_hit),
        ),
        patch(
            "unifideck.services.metadata_store_native.translate_text_fields",
            new=AsyncMock(return_value=translations),
        ),
    ):
        result = await fetch_store_native(game, config=None)

    assert result["developer"] == "Circle Forest"
    assert result["publisher"] == "Circle Forest"
    assert result["release_date"] == "1 May, 2023"
    assert result["description"] == "A dark fairy-tale RPG set in the woods."
    assert result["genres"] == ["RPG", "Fantasy"]
    assert result["original_title"] == "赤ずきんの森"
    assert result["review_score"] == 8
    assert result["review_percentage"] == 88
    assert 3 in result["store_tags"]
    assert result["store_categories"] == [2]
    assert result[STORE_NATIVE_SCHEMA_KEY] == STORE_NATIVE_SCHEMA


@pytest.mark.asyncio
async def test_metadata_service_enriches_and_replaces_stale_negative_cache() -> None:
    cache = _MemCache({
        "metadata": {
            "dlsite:RJ259845": {"_negative": True, "title": "Red Hood's Woods"},
        },
        "steam_real_appid": {"2147483700": -1},
        "steam_appid_miss": {"2147483700": "Red Hood's Woods"},
    })
    game = Game(
        app_id=2147483700,
        store="dlsite",
        store_game_id="RJ259845",
        title="Red Hood's Woods",
        original_title="赤ずきんの森",
        metadata={
            "maker": "Circle Forest",
            "description": "Explore the woods.",
            "work_type": "RPG",
            "release_date": "2023-05-01",
            "tags": ["Fantasy"],
        },
    )

    # Pre-store-native negative marker triggers re-enrichment automatically.
    assert has_complete_metadata(cache, game) is False  # type: ignore[arg-type]

    svc = MetadataService(bus=SimpleNamespace(), cache=cache)  # type: ignore[arg-type]
    with (
        patch(
            "unifideck.services.metadata_sources.fetch_steam_store",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "unifideck.services.metadata_sources.fetch_unifidb",
            new=AsyncMock(return_value={"description": None, "genres": []}),
        ),
        patch(
            "unifideck.services.metadata_store_native.translate_text_fields",
            new=AsyncMock(return_value={}),
        ),
    ):
        enriched = await svc.enrich(game)

    assert enriched["description"] == "Explore the woods."
    assert enriched["developer"] == "Circle Forest"
    assert enriched["genres"] == ["RPG", "Fantasy"]
    assert has_complete_metadata(cache, game) is True  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_metadata_display_and_library_facets_surface_store_native_data() -> None:
    rebuilt = build_game_from_info(
        {
            "app_id": 2147483700,
            "store": "dlsite",
            "store_game_id": "RJ259845",
            "title": "Red Hood's Woods",
            "original_title": "赤ずきんの森",
            "metadata": {"work_type": "RPG"},
        },
        2147483700,
    )
    assert rebuilt.original_title == "赤ずきんの森"

    enriched = {
        "developer": "Circle Forest",
        "publisher": "Circle Forest",
        "release_date": "1 May, 2023",
        "description": "Explore the woods.",
        "genres": ["RPG", "Fantasy"],
        "original_title": "赤ずきんの森",
        "store_tags": [3, 23],
        "store_categories": [2],
        "review_score": 8,
        "review_percentage": 88,
        STORE_NATIVE_SCHEMA_KEY: STORE_NATIVE_SCHEMA,
    }
    payload = build_payload(rebuilt, enriched, 0, {}, {})
    assert payload["original_title"] == "赤ずきんの森"
    assert payload["developer"] == "Circle Forest"
    assert payload["release_date"] == "1 May, 2023"
    assert payload["genres"] == ["RPG", "Fantasy"]
    assert payload["store_url"] == "https://www.dlsite.com/home/work/=/product_id/RJ259845.html"

    # Facets fall back to store-native release_date, tags, categories, and reviews!
    cache = _MemCache({"metadata": {"dlsite:RJ259845": enriched}})
    facets = build_enrichment_map(cache, [rebuilt])
    rec = facets["2147483700"]
    assert rec["release_date"] == "1 May, 2023"
    assert rec["store_tag"] == [3, 23]
    assert rec["store_category"] == [2]
    assert rec["review_score"] == 8
    assert rec["review_percentage"] == 88

    # merge_metadata_layers never lets None/empty wipe populated lower layers.
    assert merge_metadata_layers(
        {"description": "Keep me", "genres": ["RPG"]},
        {"description": None, "genres": [], "developer": "UnifiDB Dev"},
    ) == {"description": "Keep me", "genres": ["RPG"], "developer": "UnifiDB Dev"}

    # Desktop Steam (Millennium) shortcut_metadata synthesis works without a Steam AppID.
    from unifideck.rpc.mixins.store import StoreRPCMixin

    rpc: Any = StoreRPCMixin()
    rpc.cache = cache
    rpc.sync_service = SimpleNamespace(get_all_games=lambda: [rebuilt])
    response = await rpc.get_steam_metadata_cache()
    shaped = response["shortcut_metadata"]["2147483700"]
    assert shaped["name"] == "Red Hood's Woods"
    assert shaped["developers"] == ["Circle Forest"]
    assert shaped["publishers"] == ["Circle Forest"]
    assert shaped["release_date"] == {"date": "1 May, 2023"}
    assert "Original title: 赤ずきんの森" in shaped["short_description"]
    assert shaped["website"] == "https://www.dlsite.com/home/work/=/product_id/RJ259845.html"


@pytest.mark.asyncio
async def test_store_product_apis_and_itch_short_text_provide_descriptions() -> None:
    from unifideck.services.metadata_store_apis import (
        parse_dlsite_product,
        parse_jastusa_product,
    )

    dl = parse_dlsite_product(
        {
            "intro_s": "Dark Fairytale RPG, English Version",
            "maker_name_en": "Eeny, meeny, miny, moe?",
            "regist_date": "2019-07-29 00:00:00",
            "genres": [{"name": "Fantasy"}, {"name": "Horror"}],
            "rate_average_star": 46,
            "rate_count_detail": {"5": 148, "4": 41, "3": 17},
        },
        clean_description=clean_description,
        normalize_release_date=normalize_release_date,
    )
    assert dl["description"] == "Dark Fairytale RPG, English Version"
    assert dl["developer"] == "Eeny, meeny, miny, moe?"
    assert dl["release_date"] == "29 Jul, 2019"
    assert dl["genres"] == ["Fantasy", "Horror"]
    assert dl["review_score"] == 8
    assert dl["review_percentage"] == 92

    jast = parse_jastusa_product(
        {
            "shortDescription": "The police&#39;s most useless division.",
            "description": "<p>Superpowered detective-noir.</p>",
            "releaseDate": "2024-04-17 03:38:00",
            "publishers": [{"name": "Shiravune"}],
        },
        clean_description=clean_description,
        normalize_release_date=normalize_release_date,
    )
    assert "The police's most useless division." in jast["description"]
    assert "Superpowered detective-noir." in jast["description"]
    assert jast["release_date"] == "17 Apr, 2024"
    assert jast["publisher"] == "Shiravune"

    # itch.io uses short_text from library sync without hitting VNDB.
    itch_game = Game(
        app_id=2147483705,
        store="itch",
        store_game_id="12345",
        title="Ritual Board",
        metadata={"short_text": "A creepy ritualistic board game."},
    )
    with patch(
        "unifideck.services.metadata_store_native.translate_text_fields",
        new=AsyncMock(return_value={}),
    ):
        itch_meta = await fetch_store_native(itch_game, config=None)
    assert itch_meta["description"] == "A creepy ritualistic board game."
    assert itch_meta[STORE_NATIVE_SCHEMA_KEY] == STORE_NATIVE_SCHEMA


def test_fanza_library_ids_and_title_matching() -> None:
    from unifideck.core.title_translator import strip_promo_tags
    from unifideck.services.metadata_store_native import _norm_title_key

    cover = {"cover_url": "https://example.org/next_0266pl.jpg"}
    assert store_game_url("dmm", "dlsoft_next_0266_1", "", cover).endswith("/detail/next_0266/")
    assert store_game_url("dmm", "dlsoft_next_0266_1", "").endswith("/detail/next_0266_1/")
    assert store_game_url("dmm", "doujin_d_823484", "").endswith("/cid=d_823484/")
    assert strip_promo_tags("劉旗の大望【萌えゲーアワード2019 受賞】") == "劉旗の大望"
    assert _norm_title_key("\uff14〜乙女耀乱☆三国志演義") == _norm_title_key("4\uff5e乙女艶乱☆三国志演義")
    assert _norm_title_key("英雄譚4") != _norm_title_key("英雄譚5")


@pytest.mark.asyncio
async def test_fanza_topup_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from unifideck.services import metadata_store_native as native

    game = Game(app_id=1, store="dmm", store_game_id="doujin_d_123", title="A", metadata={"maker": "M", "genre": "ゲーム"})
    page = """<script type="application/ld+json">{"@type":"Product","description":"Game",
        "aggregateRating":{"ratingValue":"4.5","ratingCount":"10"}}</script>
        <dt>配信開始日</dt><dd>2026/12/25 00:00</dd><dt>ゲームジャンル</dt><dd>Novel</dd>"""
    monkeypatch.setattr(native, "fetch_dmm_product", AsyncMock(side_effect=["", page]))
    monkeypatch.setattr(native, "fetch_vndb_fallback", AsyncMock(return_value={}))
    monkeypatch.setattr(native, "translate_text_fields", AsyncMock(return_value={}))
    assert native.needs_store_native_topup(game, {"_store_native_v": STORE_NATIVE_SCHEMA})
    failed = await native.fetch_store_native(game)
    assert not native.needs_store_native_topup(game, failed)
    failed["_fanza_retry"] = 1
    assert native.needs_store_native_topup(game, failed)
    full = await native.fetch_store_native(game)
    assert full["description"] == "Game" and full["release_date"] == "25 Dec, 2026"
    assert full["genres"] == ["Novel"] and full["review_percentage"] == 90
    assert full["_fanza_retry"] == 0
    assert full["fanza_rating"] == {"stars": 4.5, "count": 10}
    low = native._parse_fanza(page.replace('"10"', '"2"'))
    assert low["fanza_rating"]["count"] == 2 and "review_score" not in low


@pytest.mark.asyncio
@pytest.mark.parametrize(("maker", "expected"), [
    ("ソフトハウスキャラ", "Soft House Chara"),
    ("きょくちょ局", "Kyockchokyock"),
    ("未知の会社", "未知の会社"),
    ("BaseSon", "BaseSon"),
])
async def test_fanza_studios_are_not_machine_translated(monkeypatch, maker, expected):
    from unifideck.services import metadata_store_native as native

    translate = AsyncMock(return_value={"説明": "Synopsis", maker: "wrong"})
    monkeypatch.setattr(native, "translate_text_fields", translate)
    game = Game(1, "dmm", "dlsoft_test", "Test", metadata={"maker": maker, "description": "説明"})
    monkeypatch.setattr(native, "fetch_dmm_product", AsyncMock(return_value=""))
    monkeypatch.setattr(native, "fetch_vndb_fallback", AsyncMock(return_value={}))
    result = await native.fetch_store_native(game)
    assert result["developer"] == result["publisher"] == expected
    assert result["description"] == "Synopsis"
    assert maker not in translate.await_args.args[0]
    game.metadata["publisher"] = "別の出版社"
    original = await native.fetch_store_native(game, config={"sync.title_language": "original"})
    assert original["developer"] == maker
    assert original["publisher"] == "別の出版社"
