"""Unit tests for iroh P2P save sync (client, save paths, strategy, service)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.event_bus.event_bus import EventBus
from unifideck.services.cloud_save.iroh_client import (
    IrohClient,
    load_iroh_settings,
    save_iroh_settings,
)
from unifideck.services.cloud_save.iroh_save_paths import (
    RGSS_SAVE_GLOBS,
    resolve_iroh_save_target,
)
from unifideck.services.cloud_save.iroh_strategy import IrohCloudSaveStrategy
from unifideck.services.cloud_save.safety import SaveConflictError
from unifideck.services.cloud_save.service import CloudSaveService
from unifideck.services.shortcut.games_map import GameMapEntry, format_games_map


class _DictConfig:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = dict(initial or {})

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def get_bool(self, key: str, default: bool = False) -> bool:
        return bool(self._data.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value


def test_iroh_settings_persistence_and_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    cfg = _DictConfig()

    initial = load_iroh_settings(cfg)
    assert initial["enabled"] is False
    assert initial["scope"] == "all"

    saved = save_iroh_settings(
        {"enabled": True, "scope": "fallback", "paired": True, "doc_id": "abc123"},
        cfg,
    )
    assert saved["enabled"] is True
    assert saved["scope"] == "fallback"
    assert cfg.get("cloud.iroh_enabled") is True
    assert cfg.get("cloud.iroh_scope") == "fallback"

    settings_file = tmp_path / "data" / "unifideck" / "iroh" / "settings.json"
    assert settings_file.is_file()
    assert (settings_file.stat().st_mode & 0o777) == 0o600

    reloaded = load_iroh_settings(None)
    assert reloaded["enabled"] is True
    assert reloaded["paired"] is True
    assert reloaded["doc_id"] == "abc123"


def test_resolve_iroh_save_target_detects_rgss_and_dedicated_subdirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    games_map = tmp_path / "data" / "unifideck" / "games.map"
    games_map.parent.mkdir(parents=True, exist_ok=True)

    # 1. RGSS game (saves live in root alongside Game.rgss3a)
    rgss_dir = tmp_path / "Games" / "KingExit"
    rgss_dir.mkdir(parents=True)
    rgss_exe = rgss_dir / "Game.exe"
    rgss_exe.write_bytes(b"MZ")
    (rgss_dir / "Game.rgss3a").write_bytes(b"RGSSAD")

    # 2. RPG Maker MV game (dedicated www/save subdir)
    mv_dir = tmp_path / "Games" / "MVGame"
    (mv_dir / "www" / "save").mkdir(parents=True)
    mv_exe = mv_dir / "Game.exe"
    mv_exe.write_bytes(b"MZ")

    games_map.write_text(
        format_games_map({
            "dlsite:RJ1": GameMapEntry(str(rgss_exe), str(rgss_dir), -1),
            "jastusa:42": GameMapEntry(str(mv_exe), str(mv_dir), -2),
        }),
        encoding="utf-8",
    )
    cfg = _DictConfig({"paths.games_map": str(games_map)})

    t_rgss = resolve_iroh_save_target(
        "dlsite", "RJ1", local_save_root=str(tmp_path / "saves"), config=cfg,
    )
    assert t_rgss is not None
    assert Path(t_rgss.save_dir) == rgss_dir
    assert t_rgss.include_globs == RGSS_SAVE_GLOBS

    t_mv = resolve_iroh_save_target(
        "jastusa", "42", local_save_root=str(tmp_path / "saves"), config=cfg,
    )
    assert t_mv is not None
    assert Path(t_mv.save_dir) == mv_dir / "www" / "save"
    assert t_mv.include_globs == ()

    # 3. Manual override wins over auto-detection
    custom = tmp_path / "custom_saves"
    custom.mkdir()
    cfg.set("games.RJ1.save_path", str(custom))
    t_override = resolve_iroh_save_target(
        "dlsite", "RJ1", local_save_root=str(tmp_path / "saves"), config=cfg,
    )
    assert t_override is not None
    assert t_override.save_dir == str(custom)
    assert t_override.include_globs == ()


@pytest.mark.asyncio
async def test_iroh_strategy_globbed_push_pull_and_empty_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    games_map = tmp_path / "data" / "unifideck" / "games.map"
    games_map.parent.mkdir(parents=True, exist_ok=True)

    rgss_dir = tmp_path / "Games" / "KingExit"
    rgss_dir.mkdir(parents=True)
    exe = rgss_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (rgss_dir / "Game.rgss3a").write_bytes(b"RGSSAD")
    games_map.write_text(
        format_games_map({"dlsite:RJ1": GameMapEntry(str(exe), str(rgss_dir), -1)}),
        encoding="utf-8",
    )
    cfg = _DictConfig({"paths.games_map": str(games_map)})

    iroh = MagicMock(spec=IrohClient)
    iroh.is_active.return_value = True
    iroh.push_save = AsyncMock(return_value={"ok": True})
    iroh.pull_save = AsyncMock(return_value={"ok": True, "extracted_files": 1})
    iroh.get_save_info = AsyncMock(
        return_value={"has_saves": True, "timestamp": 1000.0, "file_count": 1, "total_bytes": 12},
    )

    strat = IrohCloudSaveStrategy(
        "dlsite", str(tmp_path / "saves"), iroh, config=cfg,
    )

    # Empty RGSS dir refuses upload with hard SaveConflictError (never wipes cloud)
    with pytest.raises(SaveConflictError) as exc_info:
        await strat.sync_up("RJ1", auto=True)
    assert exc_info.value.hard is True
    iroh.push_save.assert_not_awaited()

    # Create a real save file -> pushes ONLY with RGSS_SAVE_GLOBS
    (rgss_dir / "Save01.rvdata2").write_bytes(b"progress-data")
    assert await strat.sync_up("RJ1", auto=False) is True
    iroh.push_save.assert_awaited_once_with(
        "dlsite", "RJ1", str(rgss_dir), include_globs=RGSS_SAVE_GLOBS,
    )

    # Pull succeeds
    assert await strat.sync_down("RJ1", force=True) is True
    iroh.pull_save.assert_awaited_once_with("dlsite", "RJ1", str(rgss_dir))


@pytest.mark.asyncio
async def test_cloud_save_service_dispatches_all_stores_when_iroh_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    cfg = _DictConfig({"cloud.enabled": True})
    bus = EventBus()
    svc = CloudSaveService(
        bus=bus, local_save_root=str(tmp_path / "saves"), config=cfg,
    )

    # Inactive by default: dlsite is unsupported, gog uses native strategy
    assert svc.iroh_active_for("dlsite", "RJ1") is False
    assert svc._strategy_for("dlsite", "RJ1") is None
    assert svc._strategy_for("gog", "123") is svc._strategies["gog"]

    # Enable + pair with scope="all": EVERY store routes through IrohCloudSaveStrategy
    save_iroh_settings(
        {"enabled": True, "paired": True, "scope": "all", "doc_id": "doc1"}, cfg,
    )
    assert svc.iroh_active_for("dlsite", "RJ1") is True
    assert svc.iroh_active_for("gog", "123") is True
    assert isinstance(svc._strategy_for("dlsite", "RJ1"), IrohCloudSaveStrategy)
    assert isinstance(svc._strategy_for("gog", "123"), IrohCloudSaveStrategy)

    # Switch to scope="fallback": dlsite uses iroh, gog with native cloud keeps GOG strategy
    save_iroh_settings({"scope": "fallback"}, cfg)
    monkeypatch.setattr(svc, "_cloud_supported", lambda s, g: s == "gog")
    assert svc.iroh_active_for("dlsite", "RJ1") is True
    assert svc.iroh_active_for("gog", "123") is False
    assert svc._strategy_for("gog", "123") is svc._strategies["gog"]
    await svc.stop()


@pytest.mark.asyncio
async def test_native_steam_game_discovery_tracking_and_idle_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.rpc.mixins.launch import LaunchRPCMixin
    from unifideck.services.cloud_save.iroh_steam_games import (
        discover_installed_steam_games,
        is_tracked_steam_game,
        set_tracked_steam_game,
    )

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))

    steamapps = tmp_path / ".local" / "share" / "Steam" / "steamapps"
    game_dir = steamapps / "common" / "DarkSoulsPTDE"
    (game_dir / "savedata").mkdir(parents=True)
    (game_dir / "savedata" / "DRAKS0005.sl2").write_bytes(b"souls-save")
    pfx_dir = steamapps / "compatdata" / "211420" / "pfx" / "drive_c"
    pfx_dir.mkdir(parents=True)

    (steamapps / "appmanifest_211420.acf").write_text(
        '"AppState"\n{\n  "appid" "211420"\n  "name" "DARK SOULS: Prepare To Die"\n  "installdir" "DarkSoulsPTDE"\n}\n',
        encoding="utf-8",
    )
    # Proton runtime tool should be filtered out
    (steamapps / "appmanifest_1070560.acf").write_text(
        '"AppState"\n{\n  "appid" "1070560"\n  "name" "Steam Linux Runtime 1.0 (scout)"\n  "installdir" "SteamLinuxRuntime"\n}\n',
        encoding="utf-8",
    )

    installed = discover_installed_steam_games()
    assert [g["app_id"] for g in installed] == ["211420"]

    rec = set_tracked_steam_game("211420", True)
    assert rec["tracked"] is True
    assert is_tracked_steam_game(211420) is not None

    # Save path resolves to the game's savedata dir
    target = resolve_iroh_save_target(
        "steam", "211420", local_save_root=str(tmp_path / "saves"),
    )
    assert target is not None
    assert Path(target.save_dir) == game_dir / "savedata"

    # LaunchRPCMixin falls back to tracked native Steam apps
    mixin = LaunchRPCMixin()
    mixin.sync_service = MagicMock()  # type: ignore[attr-defined]
    mixin.sync_service.get_game_info.return_value = None  # type: ignore[attr-defined]
    assert mixin._resolve_app_id(211420, None, None) == (
        "steam", "211420", "DARK SOULS: Prepare To Die",
    )
    assert mixin._resolve_app_id(999999, None, None) == (None, None, None)

    # CloudSaveService skips racing sync_down on steam launch and pulls when idle
    cfg = _DictConfig({"cloud.enabled": True})
    save_iroh_settings({"enabled": True, "paired": True, "scope": "all"}, cfg)
    svc = CloudSaveService(bus=EventBus(), local_save_root=str(tmp_path / "saves"), config=cfg)
    svc.sync_down = AsyncMock(return_value=MagicMock(success=True))  # type: ignore[method-assign]

    await svc._on_game_launched(store="steam", game_id="211420")
    assert "211420" in svc._running_steam_apps
    svc.sync_down.assert_not_awaited()

    # While running, idle sync skips it
    assert await svc.sync_idle_steam_games() == 0

    # Once stopped, idle sync pulls when cloud has newer saves
    svc._running_steam_apps.discard("211420")
    strat = svc._get_iroh_strategy("steam")
    strat.get_cloud_save_info = AsyncMock(return_value={"has_saves": True, "timestamp": 500.0})  # type: ignore[method-assign]
    strat.sync_verdict = AsyncMock(return_value="cloud_newer")  # type: ignore[method-assign]
    assert await svc.sync_idle_steam_games() == 1
    svc.sync_down.assert_awaited_once_with("steam", "211420", force=False)

    set_tracked_steam_game("211420", False)
    assert is_tracked_steam_game(211420) is None
    await svc.stop()


def test_iroh_settings_survive_default_config_across_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shipped defaults (cloud.iroh_enabled=False) must not clobber persisted settings.json."""
    import json

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    save_iroh_settings(
        {"enabled": True, "scope": "fallback", "paired": True, "doc_id": "group-doc-1"},
        config=None,
    )

    # Simulate a fresh plugin boot after update where defaults/config.json returns False/all
    # and user config.json has no cloud.iroh_* keys.
    fresh_defaults_cfg = _DictConfig({"cloud.iroh_enabled": False, "cloud.iroh_scope": "all"})
    loaded = load_iroh_settings(fresh_defaults_cfg)
    assert loaded["enabled"] is True
    assert loaded["scope"] == "fallback"
    assert loaded["paired"] is True
    assert loaded["doc_id"] == "group-doc-1"

    # Also recover pairing from pair_state.json if settings.json is absent.
    iroh_dir = tmp_path / "data" / "unifideck" / "iroh"
    (iroh_dir / "settings.json").unlink()
    (iroh_dir / "pair_state.json").write_text(
        json.dumps({"doc_id": "recovered-doc", "ticket": "t", "known_peers": []}),
        encoding="utf-8",
    )
    recovered = load_iroh_settings(fresh_defaults_cfg)
    assert recovered["paired"] is True
    assert recovered["doc_id"] == "recovered-doc"
    assert recovered["enabled"] is True


@pytest.mark.asyncio
async def test_cloud_save_service_starts_and_stops_iroh_daemon_when_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    save_iroh_settings({"enabled": True, "paired": True, "doc_id": "doc-xyz"}, config=None)
    cfg = _DictConfig({"cloud.iroh_enabled": False})
    svc = CloudSaveService(bus=EventBus(), local_save_root=str(tmp_path / "saves"), config=cfg)
    svc._iroh.ensure_daemon = AsyncMock(return_value=True)  # type: ignore[method-assign]
    svc._iroh.stop_daemon = AsyncMock()  # type: ignore[method-assign]

    await svc.start()
    await asyncio.sleep(0)
    svc._iroh.ensure_daemon.assert_awaited_once()

    # Even with zero in-flight syncs, stop() must still stop the iroh daemon cleanly.
    await svc.stop()
    svc._iroh.stop_daemon.assert_awaited_once()


def test_macos_native_save_path_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.services.cloud_save.iroh_save_paths import _detect_native_os_save_target

    fake_home = tmp_path / "Users" / "ryan"
    app_support = fake_home / "Library" / "Application Support" / "Hollow Knight"
    app_support.mkdir(parents=True)
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

    target = _detect_native_os_save_target("Hollow Knight")
    assert target is not None
    assert Path(target.save_dir) == app_support

