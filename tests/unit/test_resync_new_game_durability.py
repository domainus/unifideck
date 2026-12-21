"""Regression tests for post-initial library resync durability.

Covers three interacting bugs that caused newly purchased store games (such as
an itch.io purchase after initial sync) to disappear on resync:

1. ``ShortcutService.reconcile()`` cached ``_shortcuts_loaded = True`` forever
   in a long-lived daemon, so if Steam (or another process) reverted or overwrote
   ``shortcuts.vdf`` on disk, subsequent resyncs diffed against stale memory,
   reported ``added=0``, and never re-wrote the missing shortcuts.
2. ``_collect_shortcut_icon_payload`` must expose on-disk managed AppIDs so the
   frontend never calls ``SteamClient.Apps.SetShortcutIcon`` (which flushes
   Steam's stale in-memory shortcut list back to disk) while newly written
   shortcuts are awaiting a Steam restart.
3. ``SyncGeneration.chain_is_redundant`` must compare the library's game-id
   fingerprint, not just ``(stores, count)``, so adding one game while another
   leaves does not skip metadata/artwork/compat for the new game.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import vdf

from unifideck.core.sync_generation import SyncGeneration
from unifideck.core.types import Game
from unifideck.event_bus.event_bus import EventBus
from unifideck.rpc.mixins.ui import _collect_shortcut_icon_payload
from unifideck.services.shortcut.events import _update_icons_from_grid
from unifideck.services.shortcut.service import ShortcutService
from unifideck.services.shortcut.vdf_read import read_vdf_sync

_LAUNCHER = "/home/user/.local/share/unifideck/app/bin/unifideck-launcher"


def _game(store: str, gid: str, title: str) -> Game:
    return Game(app_id=0, store=store, store_game_id=gid, title=title)


def _service(tmp_path: Path) -> ShortcutService:
    return ShortcutService(
        EventBus(),
        str(tmp_path / "shortcuts.vdf"),
        str(tmp_path / "games.map"),
        launcher_path=_LAUNCHER,
    )


def _write_vdf(path: Path, entries: dict[str, Any]) -> None:
    path.write_bytes(vdf.binary_dumps({"shortcuts": entries}))


def test_reconcile_reloads_disk_vdf_after_external_clobber(tmp_path: Path) -> None:
    """A long-lived daemon must notice when shortcuts.vdf lost a shortcut on disk."""
    svc = _service(tmp_path)
    vdf_path = Path(svc._shortcuts_path)

    g1 = _game("itch", "1001", "Existing Game")
    g2 = _game("itch", "2473768", "INNVENTURE (18+)")

    first = asyncio.run(svc.reconcile([g1]))
    assert first["added"] == 1
    snapshot_before_purchase = vdf_path.read_bytes()

    # Sync #2 adds the newly purchased game.
    second = asyncio.run(svc.reconcile([g1, g2]))
    assert second["added"] == 1
    on_disk = read_vdf_sync(str(vdf_path)).data["shortcuts"]
    inn_entry = next(e for e in on_disk.values() if e.get("AppName") == "INNVENTURE (18+)")
    original_appid = inn_entry["appid"]

    # Simulate Steam flushing its stale pre-sync table back to shortcuts.vdf.
    vdf_path.write_bytes(snapshot_before_purchase)

    # Sync #3 in the SAME daemon instance must re-read disk, re-add g2, and keep its appid.
    third = asyncio.run(svc.reconcile([g1, g2]))
    assert third["added"] == 1
    healed = read_vdf_sync(str(vdf_path)).data["shortcuts"]
    healed_inn = [e for e in healed.values() if e.get("AppName") == "INNVENTURE (18+)"]
    assert len(healed_inn) == 1
    assert healed_inn[0]["appid"] == original_appid


def test_reconcile_fails_closed_when_disk_vdf_becomes_unreadable(tmp_path: Path) -> None:
    """Reloading a corrupt shortcuts.vdf must abort cleanly without false added counts."""
    svc = _service(tmp_path)
    vdf_path = Path(svc._shortcuts_path)
    g1 = _game("itch", "1001", "Existing Game")
    asyncio.run(svc.reconcile([g1]))

    corrupt = vdf_path.read_bytes() + b"\x08\x08corrupt-tail"
    vdf_path.write_bytes(corrupt)

    counts = asyncio.run(svc.reconcile([g1]))
    assert counts == {"added": 0, "removed": 0, "kept": 0, "reclaimed": 0}
    assert vdf_path.read_bytes() == corrupt


def test_icon_update_invalidates_cached_shortcuts(tmp_path: Path) -> None:
    """Updating icon paths on disk must invalidate ShortcutService's in-memory cache."""
    svc = _service(tmp_path)
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()
    g1 = _game("itch", "2473768", "INNVENTURE (18+)")
    asyncio.run(svc.reconcile([g1]))

    on_disk = read_vdf_sync(svc._shortcuts_path).data["shortcuts"]
    aid = next(iter(on_disk.values()))["appid"]
    unsigned = (aid & 0xFFFFFFFF) | 0x80000000
    # Valid minimal 1x1 RGBA PNG.
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (grid_dir / f"{unsigned}_icon.png").write_bytes(png)

    assert svc._shortcuts_loaded is True
    updated = asyncio.run(_update_icons_from_grid(svc))
    assert updated == 1
    assert svc._shortcuts_loaded is False


def test_shortcut_icon_payload_reports_managed_vdf_appids_only(tmp_path: Path) -> None:
    """get_shortcut_icons payload lists only Unifideck-owned VDF appids."""
    vdf_path = tmp_path / "shortcuts.vdf"
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()
    _write_vdf(
        vdf_path,
        {
            "0": {
                "appid": -406685794,
                "AppName": "INNVENTURE (18+)",
                "Exe": f'"{_LAUNCHER}"',
                "LaunchOptions": "itch:2473768",
            },
            "1": {
                "appid": -12345,
                "AppName": "Manual Non-Steam Game",
                "Exe": '"/usr/bin/custom"',
                "LaunchOptions": "",
            },
        },
    )
    (grid_dir / "3888281502_icon.png").write_bytes(b"png")

    payload = _collect_shortcut_icon_payload(str(grid_dir), str(vdf_path), _LAUNCHER)
    assert "3888281502" in payload["icons"]
    assert payload["vdf_appids"] == ["3888281502"]
    assert payload["vdf_unreadable"] is False


def test_ui_rpc_get_shortcut_icons_reads_singular_shortcut_service(tmp_path: Path) -> None:
    """ServiceContainer exposes ``services.shortcut`` (singular), not ``shortcuts``."""
    from types import SimpleNamespace

    from unifideck.rpc.mixins.ui import UIRPCMixin

    vdf_path = tmp_path / "shortcuts.vdf"
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()
    _write_vdf(
        vdf_path,
        {
            "0": {
                "appid": -406685794,
                "AppName": "INNVENTURE (18+)",
                "Exe": f'"{_LAUNCHER}"',
                "LaunchOptions": "itch:2473768",
            },
        },
    )
    (grid_dir / "3888281502_icon.png").write_bytes(b"png")

    class _Host(UIRPCMixin):
        services = SimpleNamespace(
            artwork=SimpleNamespace(grid_dir=str(grid_dir)),
            shortcut=SimpleNamespace(
                _shortcuts_path=str(vdf_path),
                _launcher_path=_LAUNCHER,
            ),
        )

    payload = asyncio.run(_Host().get_shortcut_icons())
    assert payload["vdf_appids"] == ["3888281502"]
    assert "3888281502" in payload["icons"]
    assert payload["vdf_unreadable"] is False


def test_chain_redundancy_detects_swapped_game_ids_with_same_count() -> None:
    """Adding one game while removing another keeps the count equal but must not skip."""
    gen = SyncGeneration()
    stores = frozenset({"itch"})
    gen.record_chain_complete(stores, 2, frozenset({"itch:1", "itch:2"}))

    assert gen.chain_is_redundant(stores, 2, frozenset({"itch:1", "itch:2"})) is True
    assert gen.chain_is_redundant(stores, 2, frozenset({"itch:1", "itch:3"})) is False


def test_load_owned_steam_apps_uses_libraryfolders_vdf_without_acf_scan(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """When frontend owned games + libraryfolders.vdf exist, never scan appmanifest_*.acf."""
    from unifideck.core.game_grouping import load_owned_steam_apps
    from unifideck.steam import owned_games

    steam_dir = tmp_path / "Steam"
    steamapps = steam_dir / "steamapps"
    steamapps.mkdir(parents=True)
    (steamapps / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n  "0"\n  {\n    "path" "X"\n    "apps"\n    {\n'
        '      "632470" "12345"\n    }\n  }\n}\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(owned_games, "_FRONTEND_GAMES_CACHE_PATH", tmp_path / "fe.json")
    monkeypatch.setattr(owned_games, "_FRONTEND_GAMES_CACHE", None)
    owned_games.invalidate_cache()
    monkeypatch.setattr(owned_games, "find_steam_path", lambda _cfg=None: str(steam_dir))
    owned_games.save_frontend_owned_games([
        {"title": "Disco Elysium", "appid": 632470},
        {"title": "Hades", "appid": 1145360},
    ])

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("must not scan appmanifest_*.acf when libraryfolders.vdf is valid")

    monkeypatch.setattr(owned_games, "_games_from_library", _boom)

    apps = {a.appid: a for a in load_owned_steam_apps(None)}
    assert apps[632470].installed is True
    assert apps[1145360].installed is False
    owned_games.invalidate_cache()
