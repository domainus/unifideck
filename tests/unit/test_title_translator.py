"""Tests for foreign game title translation and retroactive Steam shortcut updates."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.core.title_translator import (
    has_foreign_script,
    normalize_translated_title,
    strip_promo_tags,
    translate_library_titles,
)
from unifideck.core.types import Game
from unifideck.rpc.mixins.ui import UIRPCMixin
from unifideck.services.shortcut.service import ShortcutService


class _Cfg:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = dict(data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value


def test_foreign_script_ignores_english_symbols_and_accents() -> None:
    english = [
        "Batman™ Arkham Knight",
        "BioShock® 2",
        "Bō: Path of the Teal Lotus",
        "Trüberbrook",
        "Study § Steady",
        "!Ω Factorial Omega: My Dystopian Robot Girlfriend",
        "The Witcher 3: Wild Hunt — Remastered",
        "Shadowrun: Dragonfall - Director’s Cut",
    ]
    for title in english:
        assert not has_foreign_script(title), f"unexpected match on {title!r}"

    for foreign in ("借金天国", "もんむす・くえすと!", "黑神话：悟空", "로보토미 코퍼레이션", "Мор. Утопия"):
        assert has_foreign_script(foreign), f"missed foreign script in {foreign!r}"


def test_strip_promo_tags_and_normalize() -> None:
    assert strip_promo_tags("【English.ver】King Exit") == "King Exit"
    assert strip_promo_tags("【DLsiteアワード2022受賞作】 いもおか 〜ADV〜") == "いもおか 〜ADV〜"
    assert strip_promo_tags("【体験版】") == "【体験版】"
    assert normalize_translated_title("debt heaven") == "Debt Heaven"
    assert normalize_translated_title("Acmesia ~ Harem life ~") == "Acmesia ~Harem life~"


@pytest.mark.asyncio
async def test_translate_library_titles_caches_and_restores_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    calls: list[list[str]] = []

    async def _fake_fetch(missing: list[str], target_lang: str, _settings: Any) -> dict[str, str]:
        calls.append(list(missing))
        assert target_lang == "en"
        return {
            "借金天国": "Debt Heaven",
            "背徳と廃墟島": "Immorality and Ruin Island",
        }

    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", _fake_fetch,
    )

    games = {
        "dlsite": [
            Game(app_id=1, store="dlsite", store_game_id="RJ1", title="借金天国"),
            Game(app_id=2, store="dlsite", store_game_id="RJ2", title="【English.ver】King Exit"),
            Game(app_id=3, store="dlsite", store_game_id="RJ3", title="背徳と廃墟島"),
        ],
        "gog": [
            Game(app_id=4, store="gog", store_game_id="G1", title="BioShock® 2"),
        ],
    }

    changed = await translate_library_titles(games, cfg)
    assert changed == 3
    assert [g.title for g in games["dlsite"]] == [
        "Debt Heaven", "King Exit", "Immorality and Ruin Island",
    ]
    assert [g.original_title for g in games["dlsite"]] == [
        "借金天国", "【English.ver】King Exit", "背徳と廃墟島",
    ]
    assert games["gog"][0].title == "BioShock® 2"
    assert games["gog"][0].original_title is None
    assert calls == [["借金天国", "背徳と廃墟島"]]

    # Curated English titles that also carry a foreign original_title (e.g.
    # self-hosted catalog entries) must not be overwritten by machine translation.
    curated = {
        "selfhosted": [
            Game(
                app_id=5,
                store="selfhosted",
                store_game_id="tenka-ran",
                title="Tenka Ran RPG",
                original_title="天下乱RPG",
            ),
        ],
    }
    assert await translate_library_titles(curated, cfg) == 0
    assert curated["selfhosted"][0].title == "Tenka Ran RPG"
    assert curated["selfhosted"][0].original_title == "天下乱RPG"
    assert len(calls) == 1

    # Second run reuses on-disk cache with zero network fetches.
    games2 = {
        "dlsite": [
            Game(app_id=1, store="dlsite", store_game_id="RJ1", title="借金天国"),
        ],
    }
    changed2 = await translate_library_titles(games2, cfg)
    assert changed2 == 1
    assert games2["dlsite"][0].title == "Debt Heaven"
    assert len(calls) == 1
    assert json.loads((tmp_path / "title_translation_cache.json").read_text())["google:en:借金天国"] == "Debt Heaven"

    # Switching back to "original" restores native titles cleanly.
    cfg.set("sync.title_language", "original")
    reverted = await translate_library_titles(games, cfg)
    assert reverted == 3
    assert [g.title for g in games["dlsite"]] == [
        "借金天国", "【English.ver】King Exit", "背徳と廃墟島",
    ]
    assert all(g.original_title is None for g in games["dlsite"])


@pytest.mark.asyncio
async def test_reconcile_retroactively_renames_existing_shortcuts_and_preserves_manual_edits(
    tmp_path: Path,
) -> None:
    shortcuts_path = tmp_path / "shortcuts.vdf"
    svc = ShortcutService(
        bus=MagicMock(emit=AsyncMock()),
        shortcuts_path=str(shortcuts_path),
        games_map_path=str(tmp_path / "games.map"),
        launcher_path="/usr/bin/unifideck-launcher",
    )

    g1 = Game(app_id=0, store="dlsite", store_game_id="RJ1", title="借金天国")
    g2 = Game(app_id=0, store="dlsite", store_game_id="RJ2", title="背徳と廃墟島")

    first = await svc.reconcile([g1, g2], force=False)
    assert first["added"] == 2
    assert first["renamed"] == 0

    # Simulate user manually renaming RJ2 in Steam's shortcuts.vdf.
    await svc._load_shortcuts(reload=True)
    for entry in svc._shortcuts["shortcuts"].values():
        if entry.get("LaunchOptions") == "dlsite:RJ2":
            entry["AppName"] = "My Custom Name"
    await svc._save_all()

    # Retroactive normal reconcile (force=False) with translated titles.
    g1_en = Game(app_id=0, store="dlsite", store_game_id="RJ1", title="Debt Heaven", original_title="借金天国")
    g2_en = Game(app_id=0, store="dlsite", store_game_id="RJ2", title="Immorality and Ruin Island", original_title="背徳と廃墟島")
    second = await svc.reconcile([g1_en, g2_en], force=False, sweep=False)
    assert second["added"] == 0
    assert second["removed"] == 0
    assert second["renamed"] == 1

    await svc._load_shortcuts(reload=True)
    by_launch = {
        e["LaunchOptions"]: e["AppName"]
        for e in svc._shortcuts["shortcuts"].values()
    }
    assert by_launch["dlsite:RJ1"] == "Debt Heaven"
    assert by_launch["dlsite:RJ2"] == "My Custom Name"

    # Reverting RJ1 to original restores the native title in shortcuts.vdf.
    third = await svc.reconcile([g1, g2], force=False, sweep=False)
    assert third["renamed"] == 1
    await svc._load_shortcuts(reload=True)
    by_launch2 = {
        e["LaunchOptions"]: e["AppName"]
        for e in svc._shortcuts["shortcuts"].values()
    }
    assert by_launch2["dlsite:RJ1"] == "借金天国"
    assert by_launch2["dlsite:RJ2"] == "My Custom Name"


@pytest.mark.asyncio
async def test_set_title_language_rpc_applies_retroactively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "original",
    })
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations",
        AsyncMock(return_value={"借金天国": "Debt Heaven"}),
    )

    game = Game(app_id=10, store="dlsite", store_game_id="RJ1", title="借金天国")
    saved = MagicMock()
    reconcile = AsyncMock(return_value={"added": 0, "removed": 0, "kept": 1, "reclaimed": 0, "renamed": 1})

    rpc = UIRPCMixin()
    rpc.config = cfg
    rpc.sync_service = SimpleNamespace(_all_games={"dlsite": [game]}, _save_library_cache=saved)
    rpc.services = SimpleNamespace(shortcut=SimpleNamespace(reconcile=reconcile))

    res = await rpc.set_title_language_preference("en")
    assert res == {
        "success": True,
        "language": "en",
        "updated_count": 1,
        "renamed_count": 1,
    }
    assert game.title == "Debt Heaven"
    assert game.original_title == "借金天国"
    saved.assert_called_once()
    reconcile.assert_awaited_once()
    assert reconcile.await_args.kwargs["sweep"] is False


@pytest.mark.asyncio
async def test_title_translator_uses_strict_certifi_ssl_connector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.net.ssl_helpers import ssl_ctx_strict
    from unifideck.core.title_translator import _fetch_missing_translations

    seen_ssl: list[object] = []

    def _capture_connector(*, ssl: object = None, **_kwargs: object) -> object:
        seen_ssl.append(ssl)
        return MagicMock()

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    monkeypatch.setattr(aiohttp, "TCPConnector", _capture_connector)
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_vndb_title",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator._translate_google",
        AsyncMock(return_value="Tenka Ran RPG"),
    )

    out = await _fetch_missing_translations(["天下乱RPG"], "en", ("google", "", "", ""))
    assert out == {"天下乱RPG": "Tenka Ran RPG"}
    assert seen_ssl == [ssl_ctx_strict()]


@pytest.mark.asyncio
async def test_backfill_cached_titles_translates_and_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.core.title_translator import backfill_cached_titles

    cfg = _Cfg({"paths.games_map": str(tmp_path / "games.map")})
    game = Game(app_id=99, store="selfhosted", store_game_id="tenka-ran", title="天下乱RPG")
    saved = MagicMock()
    reconcile = AsyncMock(return_value={"renamed": 1})
    sync_svc = SimpleNamespace(_all_games={"selfhosted": [game]}, _save_library_cache=saved)
    shortcut_svc = SimpleNamespace(reconcile=reconcile)

    monkeypatch.setattr(
        "unifideck.core.title_translator.network_reachable",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations",
        AsyncMock(return_value={"天下乱RPG": "Tenka Ran RPG"}),
    )

    updated = await backfill_cached_titles(sync_svc, shortcut_svc, cfg)
    assert updated == 1
    assert game.title == "Tenka Ran RPG"
    assert game.original_title == "天下乱RPG"
    saved.assert_called_once()
    reconcile.assert_awaited_once_with([game], force=False, sweep=False)


@pytest.mark.asyncio
async def test_backfill_rechecks_already_translated_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.core.title_translator import backfill_cached_titles

    cache_path = tmp_path / "title_translation_cache.json"
    cache_path.write_text(json.dumps({
        "loc:en:神採りアルケミーマイスター": "__mt__",
        "google:en:神採りアルケミーマイスター": "Divine Alchemy Meister",
    }))
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    game = Game(
        app_id=98,
        store="dlsite",
        store_game_id="RJ98",
        title="Divine Alchemy Meister",
        original_title="神採りアルケミーマイスター",
    )
    saved = MagicMock()
    reconcile = AsyncMock(return_value={"renamed": 1})
    sync_svc = SimpleNamespace(_all_games={"dlsite": [game]}, _save_library_cache=saved)
    shortcut_svc = SimpleNamespace(reconcile=reconcile)
    fetch_mock = AsyncMock(return_value={"神採りアルケミーマイスター": "Kamidori Alchemy Meister"})

    monkeypatch.setattr(
        "unifideck.core.title_translator.network_reachable",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", fetch_mock,
    )

    updated = await backfill_cached_titles(sync_svc, shortcut_svc, cfg)
    assert updated == 1
    assert game.title == "Kamidori Alchemy Meister"
    assert game.original_title == "神採りアルケミーマイスター"
    fetch_mock.assert_awaited_once_with(
        ["神採りアルケミーマイスター"], "en", ("google", "", "", ""),
    )
    saved.assert_called_once()
    reconcile.assert_awaited_once_with([game], force=False, sweep=False)


def test_resolve_app_name_recovers_when_steam_reverts_to_original_title() -> None:
    from unifideck.services.shortcut.user_title import resolve_app_name

    # Steam flushed its in-memory shortcuts.vdf back to original_title after
    # registry recorded the translated title — must still apply store_title.
    assert (
        resolve_app_name(
            "天下乱RPG", "Chaos RPG", "Chaos RPG", original_title="天下乱RPG",
        )
        == "Chaos RPG"
    )
    # Genuine manual user rename is still preserved.
    assert (
        resolve_app_name(
            "My Custom Name", "Chaos RPG", "Chaos RPG", original_title="天下乱RPG",
        )
        == "My Custom Name"
    )


@pytest.mark.asyncio
async def test_vndb_localization_prefers_official_en_and_rejects_unrelated_hits() -> None:
    from unifideck.core.title_localization import lookup_vndb_title

    def _session_returning(results: list[dict[str, Any]]) -> Any:
        class _Resp:
            status = 200

            async def json(self, content_type: Any = None) -> dict[str, Any]:
                return {"results": results}

            async def __aenter__(self) -> _Resp:
                return self

            async def __aexit__(self, *_args: object) -> None:
                pass

        class _Sess:
            def post(self, *_args: object, **_kwargs: object) -> _Resp:
                return _Resp()

        return _Sess()

    # 1. Official English title wins over romanized canonical title.
    official = _session_returning([{
        "id": "v97",
        "title": "Saya no Uta",
        "alttitle": "沙耶の唄",
        "titles": [
            {"lang": "ja", "title": "沙耶の唄", "official": True},
            {"lang": "en", "title": "Saya no Uta ~ The Song of Saya", "official": True},
        ],
    }])
    assert await lookup_vndb_title(official, "沙耶の唄") == "Saya no Uta ~ The Song of Saya"

    # 2. Canonical VNDB title used when no en entry exists (with width folding).
    canonical = _session_returning([{
        "id": "v47866",
        "title": "Monmusu Quest! Paradox RPG Shuushou",
        "alttitle": "もんむす・くえすと！ ぱらどっくすRPG終章",
        "titles": [{"lang": "ja", "title": "もんむす・くえすと！ ぱらどっくすRPG終章"}],
    }])
    assert (
        await lookup_vndb_title(canonical, "もんむす・くえすと! ぱらどっくすRPG終章")
        == "Monmusu Quest! Paradox RPG Shuushou"
    )

    # 3. Unrelated DLC/character search result must be rejected (strict equality).
    unrelated = _session_returning([{
        "id": "v5652",
        "title": "Kamidori Alchemy Meister",
        "alttitle": "神採りアルケミーマイスター",
        "titles": [{"lang": "ja", "title": "神採りアルケミーマイスター"}],
    }])
    assert await lookup_vndb_title(unrelated, "ハンナさんの巡礼旅行記") is None


@pytest.mark.asyncio
async def test_vndb_localization_supports_target_languages_and_dash_variants() -> None:
    from unifideck.core.title_localization import lookup_vndb_title

    def _session_returning(results: list[dict[str, Any]]) -> Any:
        class _Resp:
            status = 200

            async def json(self, content_type: Any = None) -> dict[str, Any]:
                return {"results": results}

            async def __aenter__(self) -> _Resp:
                return self

            async def __aexit__(self, *_args: object) -> None:
                pass

        class _Sess:
            def post(self, *_args: object, **_kwargs: object) -> _Resp:
                return _Resp()

        return _Sess()

    localizations = _session_returning([{
        "id": "v97",
        "title": "Saya no Uta",
        "alttitle": "沙耶の唄",
        "titles": [
            {"lang": "ja", "title": "沙耶の唄", "official": True},
            {"lang": "en", "title": "Saya no Uta ~ The Song of Saya", "official": True},
            {"lang": "zh-Hans", "title": "沙耶之歌", "official": True},
            {"lang": "zh-Hans", "title": "沙耶之歌（民间）", "official": False},
        ],
    }])
    assert await lookup_vndb_title(localizations, "沙耶の唄", "zh-CN") == "沙耶之歌"
    assert await lookup_vndb_title(localizations, "沙耶の唄", "zh-Hans") == "沙耶之歌"

    dashed = _session_returning([{
        "id": "v60096",
        "title": "Maid Kyouiku -Botsuraku Kizoku Rurikawa Tsubaki to Maid-tachi-",
        "alttitle": "メイド教育ー没落貴族・瑠璃川椿とメイドたちー",
        "titles": [
            {"lang": "ja", "title": "メイド教育ー没落貴族・瑠璃川椿とメイドたちー", "official": True},
        ],
    }])
    assert (
        await lookup_vndb_title(dashed, "メイド教育-没落貴族・瑠璃川椿とメイドたち-")
        == "Maid Kyouiku -Botsuraku Kizoku Rurikawa Tsubaki to Maid-tachi-"
    )


@pytest.mark.asyncio
async def test_vndb_localization_ignores_store_edition_suffixes_and_uses_unique_prefix() -> None:
    from unifideck.core.title_localization import lookup_vndb_title

    def _session_returning(results: list[dict[str, Any]]) -> Any:
        class _Resp:
            status = 200

            async def json(self, content_type: Any = None) -> dict[str, Any]:
                return {"results": results}

            async def __aenter__(self) -> _Resp:
                return self

            async def __aexit__(self, *_args: object) -> None:
                pass

        class _Sess:
            def post(self, *_args: object, **_kwargs: object) -> _Resp:
                return _Resp()

        return _Sess()

    toushin = _session_returning([{
        "id": "v849",
        "title": "Toushin Toshi III",
        "alttitle": "闘神都市III",
        "titles": [{"lang": "ja", "title": "闘神都市III", "official": True}],
    }])
    assert await lookup_vndb_title(toushin, "闘神都市III 廉価版") == "Toushin Toshi III"

    terminus = _session_returning([{
        "id": "v36293",
        "title": "Terminus Historia - Kyoukai Sen'eki -",
        "alttitle": "Terminus Historia - 境界戦役 -",
        "titles": [],
    }])
    assert (
        await lookup_vndb_title(terminus, "Terminus Historia | 境界戦役(R18パッチ)")
        == "Terminus Historia - Kyoukai Sen'eki -"
    )

    spin_off = _session_returning([{
        "id": "v19661",
        "title": "Tsumamigui 3 Spin-off",
        "alttitle": "妻みぐい3 スピンオフ",
        "titles": [],
    }])
    assert (
        await lookup_vndb_title(spin_off, "妻みぐい3 スピンオフ 純愛寝取られセット")
        == "Tsumamigui 3 Spin-off"
    )

    wrong_number = _session_returning([{
        "id": "v888",
        "title": "Toushin Toshi",
        "alttitle": "闘神都市",
        "titles": [],
    }])
    assert await lookup_vndb_title(wrong_number, "闘神都市3") is None


@pytest.mark.asyncio
async def test_cached_vndb_title_wins_over_cached_machine_translation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = tmp_path / "title_translation_cache.json"
    cache_path.write_text(json.dumps({
        "loc:en:神採りアルケミーマイスター": "Kamidori Alchemy Meister",
        "google:en:神採りアルケミーマイスター": "Divine Alchemy Meister",
    }))
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    fetch_mock = AsyncMock(return_value={})
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", fetch_mock,
    )

    game = Game(app_id=8, store="dlsite", store_game_id="RJ8", title="神採りアルケミーマイスター")
    changed = await translate_library_titles({"dlsite": [game]}, cfg)
    assert changed == 1
    assert game.title == "Kamidori Alchemy Meister"
    fetch_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_cached_machine_translation_rechecks_vndb_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    cache_path = tmp_path / "title_translation_cache.json"
    cache_path.write_text(json.dumps({
        "loc:en:神採りアルケミーマイスター": "__mt__",
        "loc_checked:en:神採りアルケミーマイスター": "1",
        "google:en:神採りアルケミーマイスター": "Divine Alchemy Meister",
    }))
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    lookup_mock = AsyncMock(return_value="Kamidori Alchemy Meister")
    google_mock = AsyncMock(return_value="Divine Alchemy Meister")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title", lookup_mock)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    game = Game(app_id=9, store="dlsite", store_game_id="RJ9", title="神採りアルケミーマイスター")
    changed = await translate_library_titles({"dlsite": [game]}, cfg)
    assert changed == 1
    assert game.title == "Kamidori Alchemy Meister"
    lookup_mock.assert_awaited_once()
    google_mock.assert_not_awaited()
    saved_cache = json.loads(cache_path.read_text())
    assert saved_cache["loc:en:神採りアルケミーマイスター"] == "Kamidori Alchemy Meister"
    assert "loc_checked:en:神採りアルケミーマイスター" not in saved_cache


@pytest.mark.asyncio
async def test_target_language_vndb_before_llm_and_cached_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "zh-Hans",
    })
    lookup_mock = AsyncMock(return_value="沙耶之歌")
    google_mock = AsyncMock(return_value="Machine Saya")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title", lookup_mock)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    game = Game(app_id=11, store="dlsite", store_game_id="RJ11", title="沙耶の唄")
    changed = await translate_library_titles({"dlsite": [game]}, cfg)
    assert changed == 1
    assert game.title == "沙耶之歌"
    assert game.original_title == "沙耶の唄"
    google_mock.assert_not_awaited()
    saved_cache = json.loads((tmp_path / "title_translation_cache.json").read_text())
    assert saved_cache["loc:zh-Hans:沙耶の唄"] == "沙耶之歌"

    # A true VNDB miss falls back to machine translation once, then stays cached.
    fallback_cfg = _Cfg({
        "paths.games_map": str(tmp_path / "fallback-games.map"),
        "sync.title_language": "en",
    })
    fallback_lookup = AsyncMock(return_value=None)
    fallback_google = AsyncMock(return_value="Machine Title")
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title", fallback_lookup)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", fallback_google)
    fallback_game = Game(app_id=12, store="dlsite", store_game_id="RJ12", title="借金天国")
    assert await translate_library_titles({"dlsite": [fallback_game]}, fallback_cfg) == 1
    assert fallback_game.title == "Machine Title"
    fallback_saved = json.loads((tmp_path / "title_translation_cache.json").read_text())
    assert fallback_saved["loc:en:借金天国"] == "__mt__"
    assert fallback_saved["loc_checked:en:借金天国"] == "4"

    fallback_lookup.reset_mock()
    fallback_google.reset_mock()
    second_game = Game(app_id=13, store="dlsite", store_game_id="RJ13", title="借金天国")
    assert await translate_library_titles({"dlsite": [second_game]}, fallback_cfg) == 1
    assert second_game.title == "Machine Title"
    fallback_lookup.assert_not_awaited()
    fallback_google.assert_not_awaited()


@pytest.mark.asyncio
async def test_fetch_missing_translations_prefers_vndb_before_machine_translation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.title_translator import _fetch_missing_translations

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    async def _fake_vndb(_session: Any, src: str) -> str | None:
        if src == "神採りアルケミーマイスター":
            return "Kamidori Alchemy Meister"
        return None

    google_mock = AsyncMock(return_value="Immorality and Ruin Island")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title", _fake_vndb)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    out = await _fetch_missing_translations(
        ["神採りアルケミーマイスター", "背徳と廃墟島"], "en", ("google", "", "", ""),
    )
    assert out == {
        "神採りアルケミーマイスター": "Kamidori Alchemy Meister",
        "背徳と廃墟島": "Immorality and Ruin Island",
    }
    google_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_legacy_google_cache_upgrades_to_vndb_when_loc_marker_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = tmp_path / "title_translation_cache.json"
    cache_path.write_text(json.dumps({
        "google:en:神採りアルケミーマイスター": "Divine Alchemy Meister",
    }))
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    fetch_mock = AsyncMock(return_value={
        "神採りアルケミーマイスター": "Kamidori Alchemy Meister",
    })
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", fetch_mock,
    )

    games = {
        "dlsite": [
            Game(app_id=7, store="dlsite", store_game_id="RJ7", title="神採りアルケミーマイスター"),
        ],
    }
    changed = await translate_library_titles(games, cfg)
    assert changed == 1
    assert games["dlsite"][0].title == "Kamidori Alchemy Meister"
    fetch_mock.assert_awaited_once()
    saved_cache = json.loads(cache_path.read_text())
    assert saved_cache["google:en:神採りアルケミーマイスター"] == "Kamidori Alchemy Meister"
    assert saved_cache["loc:en:神採りアルケミーマイスター"] == "__mt__"


@pytest.mark.asyncio
async def test_standard_title_aliases_apply_after_vndb_before_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.title_localization import standardize_title
    from unifideck.core.title_translator import _fetch_missing_translations

    assert (
        standardize_title("Monmusu Quest! Paradox RPG Shuushou")
        == "Monster Girl Quest! Paradox RPG Shuushou"
    )
    assert (
        standardize_title("もんむす・くえすと! ぱらどっくすRPG終章")
        == "Monster Girl Quest! ぱらどっくすRPG終章"
    )
    assert standardize_title("Monster Girl Quest - Part 2") == "Monster Girl Quest - Part 2"
    assert standardize_title("Saya no Uta") is None
    assert standardize_title("Monmusu Quest! Paradox RPG", "zh-Hans") is None

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    async def _fake_vndb(_session: Any, src: str) -> str | None:
        if src == "もんむす・くえすと! ぱらどっくすRPG終章":
            return "Monmusu Quest! Paradox RPG Shuushou"
        return None

    google_mock = AsyncMock(return_value="Machine Title")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title", _fake_vndb)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    out = await _fetch_missing_translations(
        [
            "もんむす・くえすと! ぱらどっくすRPG終章",
            "Monmusu Quest! Second Chapter: Loss Means Vamp Devour",
        ],
        "en",
        ("google", "", "", ""),
    )
    assert out == {
        "もんむす・くえすと! ぱらどっくすRPG終章": "Monster Girl Quest! Paradox RPG Shuushou",
        "Monmusu Quest! Second Chapter: Loss Means Vamp Devour":
            "Monster Girl Quest! Second Chapter: Loss Means Vamp Devour",
    }
    google_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_translate_library_titles_standardizes_cached_and_english_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = tmp_path / "title_translation_cache.json"
    cache_path.write_text(json.dumps({
        "loc:en:もんむす・くえすと! ぱらどっくすRPG終章":
            "Monmusu Quest! Paradox RPG Shuushou",
    }))
    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    fetch_mock = AsyncMock(return_value={})
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", fetch_mock,
    )
    games = {
        "dlsite": [
            Game(
                app_id=14,
                store="dlsite",
                store_game_id="RJ14",
                title="Monmusu Quest! Paradox RPG Shuushou",
                original_title="もんむす・くえすと! ぱらどっくすRPG終章",
            ),
            Game(
                app_id=15,
                store="dlsite",
                store_game_id="RJ15",
                title="Monmusu Quest! Origins: Assaulted by the Vamp",
            ),
        ],
    }
    changed = await translate_library_titles(games, cfg)
    assert changed == 2
    assert [g.title for g in games["dlsite"]] == [
        "Monster Girl Quest! Paradox RPG Shuushou",
        "Monster Girl Quest! Origins: Assaulted by the Vamp",
    ]
    assert games["dlsite"][0].original_title == "もんむす・くえすと! ぱらどっくすRPG終章"
    fetch_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_backfill_standardizes_latin_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.core.title_translator import backfill_cached_titles

    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    game = Game(
        app_id=16,
        store="dlsite",
        store_game_id="RJ16",
        title="Monmusu Quest! Origins: Assaulted by the Vamp",
    )
    saved = MagicMock()
    reconcile = AsyncMock(return_value={"renamed": 1})
    sync_svc = SimpleNamespace(_all_games={"dlsite": [game]}, _save_library_cache=saved)
    shortcut_svc = SimpleNamespace(reconcile=reconcile)
    fetch_mock = AsyncMock(return_value={})
    monkeypatch.setattr(
        "unifideck.core.title_translator.network_reachable",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations", fetch_mock,
    )

    updated = await backfill_cached_titles(sync_svc, shortcut_svc, cfg)
    assert updated == 1
    assert game.title == "Monster Girl Quest! Origins: Assaulted by the Vamp"
    fetch_mock.assert_not_awaited()
    saved.assert_called_once()
    reconcile.assert_awaited_once_with([game], force=False, sweep=False)


def _mock_http_response(status: int, payload: Any, headers: dict[str, str] | None = None) -> Any:
    class _Resp:
        def __init__(self) -> None:
            self.status = status
            self.headers = headers or {}

        async def json(self, content_type: Any = None) -> Any:
            return payload

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    return _Resp()


@pytest.mark.asyncio
async def test_vndb_prefix_matching_rejects_sequels_and_spinoffs_and_preserves_plus() -> None:
    from unifideck.core.title_localization import lookup_vndb_title

    def _session_returning(results: list[dict[str, Any]]) -> Any:
        class _Sess:
            def post(self, *_args: object, **_kwargs: object) -> Any:
                return _mock_http_response(200, {"results": results})

        return _Sess()

    # Roman numeral sequel must NOT match base game.
    toushin_base = _session_returning([{
        "id": "v888",
        "title": "Toushin Toshi",
        "alttitle": "闘神都市",
        "titles": [],
    }])
    assert await lookup_vndb_title(toushin_base, "闘神都市II") is None
    assert await lookup_vndb_title(toushin_base, "闘神都市III") is None

    # Gaiden / spin-off / MV / soundtrack must NOT match base game.
    evenicle = _session_returning([{
        "id": "v16640",
        "title": "Evenicle",
        "alttitle": "イブニクル",
        "titles": [{"lang": "en", "title": "Evenicle", "official": True}],
    }])
    assert await lookup_vndb_title(evenicle, "イブニクル外伝") is None

    witch_house = _session_returning([{
        "id": "v1",
        "title": "The Witch's House",
        "alttitle": "魔女の家",
        "titles": [{"lang": "en", "title": "The Witch's House", "official": True}],
    }])
    assert await lookup_vndb_title(witch_house, "魔女の家MV") is None
    assert await lookup_vndb_title(witch_house, "魔女の家 サウンドトラック") is None

    # PLUS edition tag is preserved rather than silently dropped.
    koihime = _session_returning([{
        "id": "v16463",
        "title": "Shin Koihime † Eiyuutan",
        "alttitle": "真・恋姫†英雄譚",
        "titles": [{"lang": "ja", "title": "真・恋姫†英雄譚", "official": True}],
    }])
    assert (
        await lookup_vndb_title(koihime, "真・恋姫†英雄譚PLUS 〜乙女艶乱☆三国志演義〜")
        == "Shin Koihime † Eiyuutan PLUS"
    )


@pytest.mark.asyncio
async def test_vndb_transient_429_retries_and_never_caches_permanent_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.title_localization import TitleLookupResult, lookup_vndb_title_result

    # 1. Single 429 followed by 200 succeeds immediately.
    responses = [
        _mock_http_response(429, {}, headers={"Retry-After": "0.01"}),
        _mock_http_response(200, {
            "results": [{
                "id": "v97",
                "title": "Saya no Uta",
                "alttitle": "沙耶の唄",
                "titles": [{"lang": "en", "title": "Saya no Uta ~ The Song of Saya", "official": True}],
            }],
        }),
    ]

    class _RetrySess:
        def __init__(self) -> None:
            self.calls = 0

        def post(self, *_args: object, **_kwargs: object) -> Any:
            resp = responses[self.calls]
            self.calls += 1
            return resp

    retry_sess = _RetrySess()
    res = await lookup_vndb_title_result(retry_sess, "沙耶の唄", "en")
    assert res.title == "Saya no Uta ~ The Song of Saya"
    assert not res.transient_error
    assert retry_sess.calls == 2

    # 2. Persistent 503 marks transient_error=True so cache stays unchecked and retries next run.
    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    cfg = _Cfg({
        "paths.games_map": str(tmp_path / "games.map"),
        "sync.title_language": "en",
    })
    vndb_mock = AsyncMock(side_effect=[
        TitleLookupResult(None, transient_error=True, source="vndb"),
        TitleLookupResult("Kamidori Alchemy Meister", transient_error=False, source="vndb"),
    ])
    google_mock = AsyncMock(return_value="Divine Alchemy Meister")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title_result", vndb_mock)
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_steam_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="steam")),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_wikidata_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="wikidata")),
    )
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    g1 = Game(app_id=21, store="dlsite", store_game_id="RJ21", title="神採りアルケミーマイスター")
    assert await translate_library_titles({"dlsite": [g1]}, cfg) == 1
    assert g1.title == "Divine Alchemy Meister"
    saved1 = json.loads((tmp_path / "title_translation_cache.json").read_text())
    assert saved1["loc:en:神採りアルケミーマイスター"] == "__mt__"
    assert "loc_checked:en:神採りアルケミーマイスター" not in saved1

    # Next run retries VNDB because loc_checked was NOT written, and upgrades cleanly.
    assert await translate_library_titles({"dlsite": [g1]}, cfg) == 1
    assert g1.title == "Kamidori Alchemy Meister"
    saved2 = json.loads((tmp_path / "title_translation_cache.json").read_text())
    assert saved2["loc:en:神採りアルケミーマイスター"] == "Kamidori Alchemy Meister"


@pytest.mark.asyncio
async def test_steam_store_external_title_lookup_exact_match_and_filters() -> None:
    from unifideck.core.title_external_sources import lookup_steam_title_result

    class _SteamSess:
        def get(self, url: str, params: dict[str, Any], **_kwargs: object) -> Any:
            if "storesearch" in url:
                term = params["term"]
                if term == "天穂のサクナヒメ" and params["l"] == "japanese":
                    return _mock_http_response(200, {
                        "items": [
                            {"id": 1682740, "name": "天穂のサクナヒメ デジタルサウンドトラック"},
                            {"id": 1356670, "name": "天穂のサクナヒメ"},
                        ],
                    })
                if term == "黑神话：悟空" and params["l"] == "schinese":
                    return _mock_http_response(200, {
                        "items": [{"id": 2358720, "name": "黑神话：悟空"}],
                    })
                if term == "音楽集":
                    return _mock_http_response(200, {
                        "items": [{"id": 999999, "name": "音楽集"}],
                    })
                return _mock_http_response(200, {"items": []})
            appid = params["appids"]
            lang = params["l"]
            if appid == "1356670" and lang == "english":
                return _mock_http_response(200, {
                    "1356670": {"success": True, "data": {"type": "game", "name": "Sakuna: Of Rice and Ruin"}},
                })
            if appid == "1356670" and lang == "schinese":
                return _mock_http_response(200, {
                    "1356670": {"success": True, "data": {"type": "game", "name": "天穗之咲稻姬"}},
                })
            if appid == "2358720" and lang == "english":
                return _mock_http_response(200, {
                    "2358720": {"success": True, "data": {"type": "game", "name": "Black Myth: Wukong"}},
                })
            if appid == "999999":
                return _mock_http_response(200, {
                    "999999": {"success": True, "data": {"type": "music", "name": "Original Soundtrack"}},
                })
            return _mock_http_response(200, {})

    sess = _SteamSess()
    en_res = await lookup_steam_title_result(sess, "天穂のサクナヒメ", "en")
    assert en_res.title == "Sakuna: Of Rice and Ruin"
    assert not en_res.transient_error

    zh_res = await lookup_steam_title_result(sess, "天穂のサクナヒメ", "zh-CN")
    assert zh_res.title == "天穗之咲稻姬"

    cn_res = await lookup_steam_title_result(sess, "黑神话：悟空", "en")
    assert cn_res.title == "Black Myth: Wukong"

    # Non-game (music/DLC) entries are rejected.
    music_res = await lookup_steam_title_result(sess, "音楽集", "en")
    assert music_res.title is None
    assert not music_res.transient_error


@pytest.mark.asyncio
async def test_wikidata_external_title_lookup_verifies_game_p31_and_handles_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import unifideck.core.title_external_sources as ext

    monkeypatch.setattr(ext, "_WIKIDATA_MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(ext, "_wikidata_next_at", 0.0)
    monkeypatch.setattr(ext, "_wikidata_cooldown_until", 0.0)

    class _WikiSess:
        def get(self, _url: str, params: dict[str, Any], **_kwargs: object) -> Any:
            if params["action"] == "wbsearchentities":
                if params["search"] == "東方紅魔郷":
                    return _mock_http_response(200, {"search": [{"id": "Q1075123"}]})
                if params["search"] == "非ゲーム項目":
                    return _mock_http_response(200, {"search": [{"id": "Q999"}]})
                if params["search"] == "レート制限テスト":
                    return _mock_http_response(429, {})
                return _mock_http_response(200, {"search": []})
            if params["ids"] == "Q1075123":
                return _mock_http_response(200, {
                    "entities": {
                        "Q1075123": {
                            "claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q7889"}}}}]},
                            "labels": {"ja": {"value": "東方紅魔郷 〜 the Embodiment of Scarlet Devil."}},
                            "aliases": {"ja": [{"value": "東方紅魔郷"}]},
                            "sitelinks": {"enwiki": {"title": "Embodiment of Scarlet Devil (video game)"}},
                        },
                    },
                })
            return _mock_http_response(200, {
                "entities": {
                    "Q999": {
                        "claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q11424"}}}}]},
                        "labels": {"ja": {"value": "非ゲーム項目"}, "en": {"value": "Some Movie"}},
                        "aliases": {},
                        "sitelinks": {},
                    },
                },
            })

    sess = _WikiSess()
    hit = await ext.lookup_wikidata_title_result(sess, "東方紅魔郷", "en")
    assert hit.title == "Embodiment of Scarlet Devil"
    assert not hit.transient_error

    # Non-video-game entity (film Q11424) is rejected.
    non_game = await ext.lookup_wikidata_title_result(sess, "非ゲーム項目", "en")
    assert non_game.title is None
    assert not non_game.transient_error

    # HTTP 429 reports transient_error=True and activates cooldown.
    limited = await ext.lookup_wikidata_title_result(sess, "レート制限テスト", "en")
    assert limited.title is None
    assert limited.transient_error
    assert ext._wikidata_cooldown_until > 0.0
    monkeypatch.setattr(ext, "_wikidata_cooldown_until", 0.0)


@pytest.mark.asyncio
async def test_vndb_canonical_romaji_defers_to_wikidata_or_steam_english(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.title_localization import TitleLookupResult
    from unifideck.core.title_translator import _fetch_missing_translations

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    async def _fake_vndb(_sess: Any, query: str, _lang: str = "en") -> TitleLookupResult:
        if query == "ランス01 光をもとめて":
            return TitleLookupResult("Rance 01 -Hikari o Motomete-", canonical_only=True, source="vndb")
        if query == "メイド教育":
            return TitleLookupResult("Maid Kyouiku", canonical_only=True, source="vndb")
        return TitleLookupResult(None, source="vndb")

    async def _fake_wiki(_sess: Any, query: str, _lang: str = "en") -> TitleLookupResult:
        if query == "ランス01 光をもとめて":
            return TitleLookupResult("Rance 01 - Quest for Hikari", source="wikidata")
        return TitleLookupResult(None, source="wikidata")

    google_mock = AsyncMock(return_value="Wrong Literal Title")
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr("unifideck.core.title_translator.lookup_vndb_title_result", _fake_vndb)
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_steam_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="steam")),
    )
    monkeypatch.setattr("unifideck.core.title_translator.lookup_wikidata_title_result", _fake_wiki)
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", google_mock)

    out = await _fetch_missing_translations(
        ["ランス01 光をもとめて", "メイド教育"], "en", ("google", "", "", ""),
    )
    assert out == {
        "ランス01 光をもとめて": "Rance 01 - Quest for Hikari",
        "メイド教育": "Maid Kyouiku",
    }
    google_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_japanese_standard_prefix_translates_suffix_and_standardizes_post_mt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    from unifideck.core.title_localization import TitleLookupResult
    from unifideck.core.title_translator import _fetch_missing_translations

    class _DummySession:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

    async def _fake_google(_sess: Any, text: str, _lang: str) -> str:
        if text == "ぱらどっくすRPG終章":
            return "Paradox RPG Final Chapter"
        if text == "未知のタイトル":
            return "Monmusu Quest! Unknown Side Story"
        return "Translated"

    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: MagicMock())
    monkeypatch.setattr(aiohttp, "ClientSession", _DummySession)
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_vndb_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="vndb")),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_steam_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="steam")),
    )
    monkeypatch.setattr(
        "unifideck.core.title_translator.lookup_wikidata_title_result",
        AsyncMock(return_value=TitleLookupResult(None, source="wikidata")),
    )
    monkeypatch.setattr("unifideck.core.title_translator._translate_google", _fake_google)

    out = await _fetch_missing_translations(
        ["もんむす・くえすと! ぱらどっくすRPG終章", "未知のタイトル", "闘神都市III"],
        "en",
        ("google", "", "", ""),
    )
    assert out["もんむす・くえすと! ぱらどっくすRPG終章"] == "Monster Girl Quest! Paradox RPG Final Chapter"
    assert not has_foreign_script(out["もんむす・くえすと! ぱらどっくすRPG終章"])
    assert out["未知のタイトル"] == "Monster Girl Quest! Unknown Side Story"
    assert out["闘神都市III"] == "Toushin Toshi III"


@pytest.mark.asyncio
async def test_backfill_works_offline_for_local_aliases_and_supports_local_llm_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.core.title_translator import backfill_cached_titles

    # 1. Local Latin standardization runs offline without needing Google reachability.
    cfg = _Cfg({"paths.games_map": str(tmp_path / "games.map"), "sync.title_language": "en"})
    latin_game = Game(
        app_id=30, store="dlsite", store_game_id="RJ30",
        title="Monmusu Quest! Origins: Assaulted by the Vamp",
    )
    saved = MagicMock()
    reconcile = AsyncMock(return_value={"renamed": 1})
    sync_svc = SimpleNamespace(_all_games={"dlsite": [latin_game]}, _save_library_cache=saved)
    shortcut_svc = SimpleNamespace(reconcile=reconcile)
    probe = AsyncMock(return_value=False)
    monkeypatch.setattr("unifideck.core.title_translator.network_reachable", probe)

    updated = await backfill_cached_titles(sync_svc, shortcut_svc, cfg)
    assert updated == 1
    assert latin_game.title == "Monster Girl Quest! Origins: Assaulted by the Vamp"
    probe.assert_not_awaited()

    # 2. Custom OpenAI host reachable while Google is unreachable still runs backfill.
    llm_cfg = _Cfg({
        "paths.games_map": str(tmp_path / "llm-games.map"),
        "sync.title_language": "en",
        "sync.title_translation_provider": "openai",
        "sync.title_translation_endpoint": "http://ollama.local:11434/v1",
    })
    jp_game = Game(app_id=31, store="dlsite", store_game_id="RJ31", title="借金天国")
    sync_svc2 = SimpleNamespace(_all_games={"dlsite": [jp_game]}, _save_library_cache=MagicMock())

    async def _selective_probe(host: str, **_kwargs: object) -> bool:
        return host == "ollama.local"

    monkeypatch.setattr("unifideck.core.title_translator.network_reachable", _selective_probe)
    monkeypatch.setattr(
        "unifideck.core.title_translator._fetch_missing_translations",
        AsyncMock(return_value={"借金天国": "Debt Heaven"}),
    )
    assert await backfill_cached_titles(sync_svc2, shortcut_svc, llm_cfg) == 1
    assert jp_game.title == "Debt Heaven"
