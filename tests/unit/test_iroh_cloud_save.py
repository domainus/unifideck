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


def _pack_v29_appinfo(apps: list[tuple[int, bytes]]) -> bytes:
    """Build a minimal Steam appinfo.vdf v29 binary file for testing."""
    import struct

    strings = ["appinfo", "ufs", "quota", "savefiles", "0"]
    str_blob = b"".join(s.encode("utf-8") + b"\x00" for s in strings)

    entries = bytearray()
    for app_id, vdf_body in apps:
        # 60-byte fixed header after app_id + size:
        # info_state(4), last_updated(4), access_token(8), sha1(20), change_number(4), bin_sha1(20)
        entry_size = 60 + len(vdf_body)
        entries += struct.pack("<II", app_id, entry_size)
        entries += b"\x00" * 60
        entries += vdf_body
    entries += struct.pack("<I", 0)  # terminator

    # Header: magic (4), universe (4), string_table_offset (8)
    str_offset = 16 + len(entries)
    header = struct.pack("<IIQ", 0x07564429, 1, str_offset)
    table = struct.pack("<I", len(strings)) + str_blob
    return header + bytes(entries) + table


def _vdf_with_ufs(*, quota: int | None = None, has_savefiles: bool = False) -> bytes:
    import struct

    # Root: appinfo(0) -> ufs(1) -> quota(2) / savefiles(3)
    def _sub(idx: int, body: bytes) -> bytes:
        return b"\x00" + struct.pack("<I", idx) + body + b"\x08"

    ufs_body = bytearray()
    if quota is not None:
        ufs_body += b"\x02" + struct.pack("<II", 2, quota)
    if has_savefiles:
        ufs_body += _sub(3, _sub(4, b""))
    if quota is None and not has_savefiles:
        return _sub(0, b"") + b"\x08"
    return _sub(0, _sub(1, bytes(ufs_body))) + b"\x08"


def test_detect_steam_cloud_apps_v29_and_remotecache(tmp_path: Path) -> None:
    from unifideck.services.cloud_save.iroh_steam_games import detect_steam_cloud_apps

    steam_root = tmp_path / "Steam"
    (steam_root / "appcache").mkdir(parents=True)
    appinfo_bytes = _pack_v29_appinfo([
        (1001, _vdf_with_ufs(quota=1048576)),
        (1002, _vdf_with_ufs(quota=0, has_savefiles=True)),
        (1003, _vdf_with_ufs(quota=0, has_savefiles=False)),
        (1004, _vdf_with_ufs()),
    ])
    (steam_root / "appcache" / "appinfo.vdf").write_bytes(appinfo_bytes)

    rc_dir = steam_root / "userdata" / "123456" / "2001"
    rc_dir.mkdir(parents=True)
    (rc_dir / "remotecache.vdf").write_text(
        '"2001"\n{\n\t"ChangeNumber"\t\t"42"\n}\n', encoding="utf-8",
    )

    cloud_ids = detect_steam_cloud_apps(steam_roots=[steam_root])
    assert cloud_ids == {"1001", "1002", "2001"}


@pytest.mark.asyncio
async def test_iroh_client_status_includes_metrics_and_degrades_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.services.cloud_save.iroh_client import IrohClient

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    client = IrohClient()
    monkeypatch.setattr(client, "binary_path", lambda: tmp_path / "unifideck-iroh")

    async def _fake_request(
        method: str, path: str, payload: dict | None = None, *, timeout_s: float = 15.0,
    ) -> dict:
        if path == "/status":
            return {
                "node_id": "node-1",
                "paired": True,
                "doc_id": "doc-1",
                "peers_connected": 1,
                "peer_ids": ["seed-1"],
                "saved_games_count": 2,
            }
        if path == "/metrics":
            return {
                "total_save_bytes": 4096,
                "total_archive_bytes": 1024,
                "total_history_snapshots": 5,
                "games": [
                    {"updated_at": 1_700_000_000, "device_id": "macbook"},
                    {"updated_at": 1_699_000_000, "device_id": "bazzite"},
                ],
            }
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(client, "_request", _fake_request)
    st = await client.status()
    assert st["running"] is True
    assert st["metrics"] == {
        "total_save_bytes": 4096,
        "total_archive_bytes": 1024,
        "total_history_snapshots": 5,
        "last_sync_ts": 1_700_000_000.0,
        "devices": ["bazzite", "macbook"],
    }

    async def _failing_metrics(
        method: str, path: str, payload: dict | None = None, *, timeout_s: float = 15.0,
    ) -> dict:
        if path == "/metrics":
            raise RuntimeError("metrics unavailable")
        return await _fake_request(method, path, payload, timeout_s=timeout_s)

    monkeypatch.setattr(client, "_request", _failing_metrics)
    st_degraded = await client.status()
    assert st_degraded["running"] is True
    assert st_degraded["metrics"] is None


def test_status_merge_cloud_info_forwards_device_id() -> None:
    from unifideck.services.cloud_save.status import _StatusMixin

    result: dict = {"has_cloud_saves": False, "remote_snapshot": None}
    _StatusMixin._merge_cloud_info(
        result,
        {
            "has_saves": True,
            "timestamp": 1_700_000_123.0,
            "file_count": 3,
            "total_bytes": 8192,
            "device_id": "galileo-deck",
        },
        None,
    )
    assert result["has_cloud_saves"] is True
    assert result["remote_snapshot"]["device_id"] == "galileo-deck"


@pytest.mark.asyncio
async def test_list_iroh_steam_games_marks_and_sorts_cloud_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.rpc.mixins.cloud_save import CloudSaveRPCMixin

    monkeypatch.setattr(
        "unifideck.services.cloud_save.iroh_steam_games.discover_installed_steam_games",
        lambda: [
            {"app_id": "10", "title": "Alpha Cloud", "install_path": str(tmp_path / "a"), "compatdata_path": ""},
            {"app_id": "20", "title": "Beta NoCloud", "install_path": str(tmp_path / "b"), "compatdata_path": ""},
            {"app_id": "30", "title": "Gamma Tracked", "install_path": str(tmp_path / "c"), "compatdata_path": ""},
        ],
    )
    monkeypatch.setattr(
        "unifideck.services.cloud_save.iroh_steam_games.load_tracked_steam_games",
        lambda: {"30": {"title": "Gamma Tracked"}},
    )
    monkeypatch.setattr(
        "unifideck.services.cloud_save.iroh_steam_games.detect_steam_cloud_apps",
        lambda *_args, **_kwargs: {"10", "30"},
    )
    monkeypatch.setattr(
        "unifideck.services.cloud_save.iroh_save_paths.resolve_iroh_save_target",
        lambda *_args, **_kwargs: None,
    )

    from types import SimpleNamespace

    mixin = CloudSaveRPCMixin()
    mixin.services = SimpleNamespace(  # type: ignore[attr-defined]
        cloudsave=SimpleNamespace(get_local_save_dir=lambda *_a: None),
    )
    res = await mixin.list_iroh_steam_games()
    assert res["success"] is True
    ordered = [(g["app_id"], g["tracked"], g["has_steam_cloud"]) for g in res["games"]]
    assert ordered == [
        ("30", True, True),
        ("20", False, False),
        ("10", False, True),
    ]


@pytest.mark.asyncio
async def test_iroh_auto_pulls_when_no_local_save_even_with_stale_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty local save folder must never be skipped as ``local_newer``."""
    from unifideck.services.cloud_save.iroh_save_paths import _detect_in_install_dir
    from unifideck.services.cloud_save.iroh_strategy import IrohCloudSaveStrategy

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    save_dir = tmp_path / "game" / "save"
    save_dir.mkdir(parents=True)

    # Proactive RPG Maker MV/MZ detection works before save/ exists.
    mv_dir = tmp_path / "mv_game"
    (mv_dir / "www").mkdir(parents=True)
    (mv_dir / "www" / "index.html").write_text("<html/>", encoding="utf-8")
    mv_target = _detect_in_install_dir(mv_dir)
    assert mv_target is not None
    assert Path(mv_target.save_dir) == mv_dir / "www" / "save"

    iroh = MagicMock()
    iroh.is_active.return_value = True
    iroh.get_save_info = AsyncMock(return_value={"has_saves": True, "timestamp": 500.0})
    iroh.pull_save = AsyncMock(return_value={"ok": True, "extracted_files": 1})

    cfg = _DictConfig({"games.RJ259845.save_path": str(save_dir)})
    strat = IrohCloudSaveStrategy("dlsite", str(tmp_path / "saves"), iroh, config=cfg)
    # Seed a stale sync record from before a reinstall/local wipe.
    strat._records.put("dlsite:RJ259845", "old-save-hash", 500.0)

    ok = await strat.sync_down("RJ259845", force=False)
    assert ok is True
    iroh.pull_save.assert_awaited_once_with("dlsite", "RJ259845", str(save_dir))


@pytest.mark.asyncio
async def test_iroh_ensure_daemon_serializes_across_separate_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two IrohClient instances calling ensure_daemon() concurrently spawn only once."""
    import asyncio

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    fake_bin = tmp_path / "unifideck-iroh"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    c1 = IrohClient()
    c2 = IrohClient()
    spawned = 0
    healthy = False

    async def _is_healthy() -> bool:
        return healthy

    def _spawn(*_args: Any, **_kwargs: Any) -> None:
        nonlocal spawned, healthy
        spawned += 1
        healthy = True

    for client in (c1, c2):
        client.binary_path = lambda: fake_bin  # type: ignore[method-assign]
        client.is_daemon_healthy = _is_healthy  # type: ignore[method-assign]
        client._spawn_daemon = _spawn  # type: ignore[method-assign]

    res1, res2 = await asyncio.gather(c1.ensure_daemon(), c2.ensure_daemon())
    assert res1 is True and res2 is True
    assert spawned == 1


@pytest.mark.asyncio
async def test_iroh_bg_sync_pulls_non_steam_updates_and_seeds_local_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Background P2P pass auto-pulls cloud_newer, seeds unpushed saves, and skips running."""
    import json

    from unifideck.core.types import Result

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    save_pull = tmp_path / "saves_pull"
    save_pull.mkdir(parents=True)
    save_seed = tmp_path / "saves_seed"
    save_seed.mkdir(parents=True)
    (save_seed / "Save01.rvdata2").write_bytes(b"save-bytes")
    save_running = tmp_path / "saves_running"
    save_running.mkdir(parents=True)

    lib_cache = tmp_path / "data" / "unifideck" / "library_cache.json"
    lib_cache.parent.mkdir(parents=True, exist_ok=True)
    lib_cache.write_text(
        json.dumps({
            "libraries": {
                "dlsite": [
                    {
                        "store": "dlsite",
                        "store_game_id": "RJ_PULL",
                        "installed": True,
                        "install_path": str(save_pull),
                    },
                    {
                        "store": "dlsite",
                        "store_game_id": "RJ_SEED",
                        "installed": True,
                        "install_path": str(save_seed),
                    },
                    {
                        "store": "dlsite",
                        "store_game_id": "RJ_RUNNING",
                        "installed": True,
                        "install_path": str(save_running),
                    },
                ],
            },
        }),
        encoding="utf-8",
    )

    save_iroh_settings({"enabled": True, "paired": True, "doc_id": "doc-bg"}, config=None)
    cfg = _DictConfig({
        "cloud.iroh_enabled": True,
        "games.RJ_PULL.save_path": str(save_pull),
        "games.RJ_SEED.save_path": str(save_seed),
        "games.RJ_RUNNING.save_path": str(save_running),
    })
    svc = CloudSaveService(bus=EventBus(), local_save_root=str(tmp_path / "saves"), config=cfg)
    svc._running_games.add(("dlsite", "RJ_RUNNING"))
    svc._iroh.is_daemon_healthy = AsyncMock(return_value=True)  # type: ignore[method-assign]
    svc._iroh.get_metrics = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "games": [
                {"store": "dlsite", "game_id": "RJ_PULL", "updated_at": 1000.0},
                {"store": "dlsite", "game_id": "RJ_RUNNING", "updated_at": 1000.0},
            ],
        },
    )
    svc.sync_down = AsyncMock(return_value=Result(success=True))  # type: ignore[method-assign]
    svc.sync_up = AsyncMock(return_value=Result(success=True))  # type: ignore[method-assign]

    counts = await svc.sync_idle_iroh_games()
    assert counts == {"pulled": 1, "pushed": 1}
    svc.sync_down.assert_awaited_once_with("dlsite", "RJ_PULL", force=False)
    svc.sync_up.assert_awaited_once_with("dlsite", "RJ_SEED", auto=True)
    await svc.stop()


@pytest.mark.asyncio
async def test_iroh_playtime_sync_handles_closed_db_without_raising(tmp_path: Path) -> None:
    """Shutting down ActivityDatabase must not raise RuntimeError inside background tasks."""
    from unifideck.services.playtime.db import ActivityDatabase
    from unifideck.services.playtime.iroh_sync import IrohPlaytimeSync

    db = ActivityDatabase(tmp_path / "playtime.db")
    iroh = MagicMock()
    iroh.is_active.return_value = True
    sync = IrohPlaytimeSync(db, iroh)

    assert await sync.push_local() is False
    assert await sync.pull_peers() == []


@pytest.mark.asyncio
async def test_iroh_ensure_daemon_stops_unresponsive_child_before_respawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ensure_daemon() must terminate a live unresponsive child instead of leaking copies."""
    import unifideck.services.cloud_save.iroh_client as ic

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(ic, "_HEALTH_WAIT_INTERVAL_S", 0.0)
    monkeypatch.setattr(ic, "_HEALTH_WAIT_ATTEMPTS", 2)

    fake_bin = tmp_path / "unifideck-iroh"
    fake_bin.write_bytes(b"bin")

    old_proc = MagicMock()
    old_proc.pid = 1111
    old_proc.poll.return_value = None

    new_proc = MagicMock()
    new_proc.pid = 2222
    new_proc.poll.return_value = None

    client = ic.IrohClient()
    client._proc = old_proc
    client.binary_path = lambda: fake_bin  # type: ignore[method-assign]

    stopped: list[int] = []
    healthy = False

    async def _stop() -> None:
        if client._proc is not None:
            stopped.append(client._proc.pid)
        client._proc = None

    async def _is_healthy() -> bool:
        return healthy

    def _spawn(*_args: object) -> None:
        nonlocal healthy
        client._proc = new_proc
        healthy = True

    client.stop_daemon = _stop  # type: ignore[method-assign]
    client.is_daemon_healthy = _is_healthy  # type: ignore[method-assign]
    client._spawn_daemon = _spawn  # type: ignore[method-assign]

    assert await client.ensure_daemon() is True
    assert stopped == [1111]
    assert client._proc is new_proc

    # If a newly spawned child never becomes healthy, stop_daemon() cleans it up too.
    healthy = False
    client._proc = None

    def _spawn_stuck(*_args: object) -> None:
        client._proc = new_proc

    client._spawn_daemon = _spawn_stuck  # type: ignore[method-assign]
    assert await client.ensure_daemon() is False
    assert stopped == [1111, 2222]
    assert client._proc is None




