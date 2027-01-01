import sys

from unifideck.services.shortcut.games_map import GameMapEntry, generate_app_id
from unifideck.services.shortcut.notproton import render, restore, target


def test_notproton_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    steam = tmp_path / "Library/Application Support/Steam"
    run = steam / "compatibilitytools.d/notproton-26.3/run"
    run.parent.mkdir(parents=True)
    config = steam / "config/config.vdf"
    config.parent.mkdir()
    launcher = "/bin/unifideck-launcher"
    key = "dlsite:RJ01554607"
    app = generate_app_id(launcher, key)
    exe = tmp_path / "King Exit/Game.exe"
    exe.parent.mkdir()
    exe.touch()
    row = GameMapEntry(str(exe), str(tmp_path), app)
    games = {key: row}
    config.write_text(f'"CompatToolMapping" {{ "{app & 0xffffffff}" {{ "name" "GE-Proton11-19" }} }}')
    assert target(key, row, launcher) is None
    run.touch(mode=0o755)
    assert target(key, row, launcher)["tool"] == "notproton-26.3"
    entry = {"appid": app, "Exe": f'"{launcher}"', "tags": {"0": "Unifideck"}, "LaunchOptions": key}
    data = {"shortcuts": {"0": entry}}
    disk = render(data, games, launcher)
    assert disk["shortcuts"]["0"]["Exe"] == f'"{exe}"'
    assert disk["shortcuts"]["0"]["LaunchOptions"] == ""
    assert entry["LaunchOptions"] == key
    restore(disk, games, launcher)
    assert disk["shortcuts"]["0"]["Exe"] == entry["Exe"]
    assert disk["shortcuts"]["0"]["LaunchOptions"] == key
    assert not target(key, row._replace(app_id=123), launcher)
    assert not target(key, row._replace(work_dir=str(steam)), launcher)
    config.write_text(config.read_text().replace("GE-Proton11-19", "custom"))
    assert not target(key, row, launcher)
    monkeypatch.setattr(sys, "platform", "linux")
    assert not target(key, row, launcher)


def test_mac_build_selection_and_native_shortcut(tmp_path, monkeypatch):
    from unifideck.stores.itch.uploads import choose_upload
    from unifideck.stores.itch.exe import upload_platform, resolve_launch_target
    from unifideck.stores.itch.library import runnable_platforms
    from unifideck.services.shortcut.notproton import DIRECT_STORES

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("UNIFIDECK_RUNTIME", "millennium")
    builds = [{"type": "default", "platforms": {os: True}, "filename": os + ".zip"}
              for os in ("linux", "windows", "osx")]
    assert choose_upload(builds) == builds[2]
    assert choose_upload(builds[:2]) == builds[1]
    assert choose_upload(builds[:1]) is None
    assert upload_platform(builds[2]) == "osx"
    assert runnable_platforms({"scannedPlatforms": ["osx-amd64", "linux-amd64"]}) == ["osx"]
    binary = tmp_path / "Game"
    binary.write_bytes(bytes.fromhex("cffaedfe"))
    binary.chmod(0o755)
    (tmp_path / "start.sh").touch()
    assert resolve_launch_target(str(tmp_path), "osx", "Game") == str(binary)
    for store in DIRECT_STORES:
        key = store + ":42"
        row = GameMapEntry(str(binary), str(tmp_path), generate_app_id("launcher", key))
        assert target(key, row, "launcher")["tool"] == ""
    binary.write_bytes(b"\x7fELF")
    assert resolve_launch_target(str(tmp_path), "osx", "Game") is None


def test_notproton_prefix_report_and_saves(tmp_path, monkeypatch):
    from unifideck.services.shortcut import notproton
    from unifideck.services.cloud_save import iroh_save_paths as saves
    from unifideck.utils import paths

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(saves.platform, "system", lambda: "Darwin")
    mapping = tmp_path / "games.map"
    mapping.write_text("dlsite:game=/games/Game.exe\t/games\t-10\n")
    monkeypatch.setattr(paths, "get_games_map_path", lambda _: str(mapping))
    folder = notproton.compat_dir(-10)
    assert folder.name == "4294967286"
    prefix = folder / "pfx"
    (prefix / "drive_c").mkdir(parents=True)
    (folder / "notproton-run.log").write_text("=== game exited status=3, killing wine prefix ===\n")
    assert notproton.session_report("dlsite:game") == {"exit": 3, "prefix": True}
    seen = []
    monkeypatch.setattr(saves, "resolve_save_dir", lambda *a, **kw: seen.append(kw["prefix_path"]))
    saves.resolve_iroh_save_target("dlsite", "game", local_save_root=str(tmp_path))
    assert seen == [str(prefix)]


async def test_notproton_repair_targets_only_game_prefix(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from unifideck.services.shortcut import notproton

    monkeypatch.setenv("HOME", str(tmp_path))
    tool = tmp_path / "notproton/run"
    monkeypatch.setattr(notproton, "repair_tool", lambda _: tool)
    monkeypatch.setattr(notproton, "prefix_busy", lambda _: False)
    process = AsyncMock(returncode=0)
    process.wait.return_value = 0
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    await notproton.run_installer(-10, tmp_path / "Setup.exe", ["/S"])
    assert spawn.call_args.args == (str(tool), "runinprefix", str(tmp_path / "Setup.exe"), "/S")
    assert spawn.call_args.kwargs["env"]["STEAM_COMPAT_DATA_PATH"] == str(notproton.compat_dir(-10))


async def test_notproton_winetricks_uses_matching_runner(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from pathlib import Path
    from unifideck.services.shortcut import notproton

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(notproton, "__file__", str(tmp_path / "py_modules/unifideck/services/shortcut/notproton.py"))
    monkeypatch.setattr(notproton, "repair_tool", lambda _: tmp_path / "run")
    monkeypatch.setattr(notproton, "prefix_busy", lambda _: False)
    bins = tmp_path / "Library/Application Support/notproton/launchers/42/runner/bin"
    bins.mkdir(parents=True)
    for name in ("wineserver", "cabextract"):
        (bins / name).touch()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/winetricks").touch()

    async def check(argv, env, cwd):
        assert argv[-2:] == ["-q", "vcrun2022"]
        assert env["WINEPREFIX"] == str(notproton.compat_dir(42) / "pfx")
        assert env["WINESERVER"] == str(bins / "wineserver")
        assert 'runinprefix "$@"' in Path(env["WINE"]).read_text()

    run = AsyncMock(side_effect=check)
    monkeypatch.setattr(notproton, "_run_helper", run)
    await notproton.run_winetricks(42, ["vcrun2022"])
    run.assert_awaited_once()


def test_mac_grid_icon_only_for_managed_windows_target(tmp_path, monkeypatch):
    import base64
    from unifideck.rpc.mixins.ui import _mac_shortcut_icons

    monkeypatch.setattr(sys, "platform", "darwin")
    key = "dlsite:42"
    appid = generate_app_id("launcher", key)
    mapping = tmp_path / "games.map"
    mapping.write_text(f"{key}=/games/Game.exe\t/games\t{appid}\n")
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"\x89PNG\r\n\x1a\n")
    uid = str(appid & 0xffffffff)
    icons = {uid: str(icon), "123": str(icon)}
    assert _mac_shortcut_icons(icons, str(mapping), "launcher") == {
        uid: base64.b64encode(icon.read_bytes()).decode("ascii")
    }
    assert not _mac_shortcut_icons(icons, str(mapping), "foreign")
    icon.write_bytes(b"not an image")
    assert not _mac_shortcut_icons(icons, str(mapping), "launcher")
