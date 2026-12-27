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
