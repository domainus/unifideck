"""Tests for Linux XDG Start Menu (.desktop) entry management."""
from __future__ import annotations

from pathlib import Path

import pytest

from unifideck.event_bus.event_bus import EventBus
from unifideck.services.shortcut import desktop_entries as de
from unifideck.services.shortcut.games_map import GameMapEntry
from unifideck.services.shortcut.service import ShortcutService


def _make_vdf_shortcut(
    *,
    appid: int,
    name: str,
    launch_options: str,
    launcher: str = "/home/ryan/.local/share/unifideck/app/bin/unifideck-launcher",
    icon: str = "",
    installed: bool = True,
) -> dict[str, object]:
    tags: dict[str, str] = {"0": "Unifideck", "1": launch_options.split(":", maxsplit=1)[0]}
    if not installed:
        tags["2"] = "Not Installed"
    return {
        "appid": appid,
        "AppName": name,
        "Exe": f'"{launcher}"',
        "LaunchOptions": launch_options,
        "icon": icon,
        "tags": tags,
    }


def test_sync_desktop_entries_writes_installed_games_with_64bit_gameid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installed games get executable .desktop entries with Steam 64-bit GameID."""
    monkeypatch.setattr(de, "steam_exec_prefix", lambda: "steam")
    app_dir = tmp_path / "applications"
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()

    # Signed -2057242026 == unsigned 2237725270 -> 64-bit GameID 9610956852116324352
    icon_file = grid_dir / "2237725270_icon.png"
    icon_file.write_bytes(b"\x89PNG\r\n\x1a\n")
    cover_file = grid_dir / "2871426449p.png"
    cover_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    launcher = "/home/ryan/.local/share/unifideck/app/bin/unifideck-launcher"
    shortcuts = {
        "shortcuts": {
            "0": _make_vdf_shortcut(
                appid=-2057242026,
                name="Red Hood's Woods (English)",
                launch_options="dlsite:RJ259845",
                launcher=launcher,
                icon=str(icon_file),
                installed=True,
            ),
            "1": _make_vdf_shortcut(
                appid=-1423540847,
                name="Beat Angel Escalayer R",
                launch_options="gog:1549831584",
                launcher=launcher,
                icon="",
                installed=True,
            ),
            "2": _make_vdf_shortcut(
                appid=-308501525,
                name="Not Installed Game",
                launch_options="dlsite:RJ115697",
                launcher=launcher,
                installed=False,
            ),
            "3": _make_vdf_shortcut(
                appid=-1000,
                name="Cloud Streaming Title",
                launch_options="microsoft:xcloud-1",
                launcher=launcher,
                installed=True,
            ),
            "4": {
                "appid": -2000,
                "AppName": "Foreign App",
                "Exe": '"/usr/bin/foreign"',
                "LaunchOptions": "dlsite:RJ259845",
                "tags": {},
            },
        },
    }
    games_map = {
        "dlsite:RJ259845": GameMapEntry("/games/rhw/English.exe", "/games/rhw", -2057242026),
        "gog:1549831584": GameMapEntry("/games/bae/Game.exe", "/games/bae", -1423540847),
        "dlsite:RJ115697": GameMapEntry("/games/stale/Game.exe", "/games/stale", -308501525),
        "microsoft:xcloud-1": GameMapEntry("xcloud", "https://xbox.com/play", -1000),
    }

    res = de.sync_desktop_entries(
        shortcuts,
        games_map,
        grid_dir=grid_dir,
        launcher_path=launcher,
        app_dir=app_dir,
        refresh_cache=False,
    )
    assert res == {"written": 2, "removed": 0}

    rhw_file = app_dir / "unifideck-2237725270.desktop"
    bae_file = app_dir / "unifideck-2871426449.desktop"
    assert rhw_file.is_file()
    assert bae_file.is_file()
    assert not (app_dir / "unifideck-3986465771.desktop").exists()

    rhw_text = rhw_file.read_text(encoding="utf-8")
    assert "Name=Red Hood's Woods (English)\n" in rhw_text
    assert "Exec=steam steam://rungameid/9610956852116324352\n" in rhw_text
    assert f"Icon={icon_file}\n" in rhw_text
    assert "Categories=Game;\n" in rhw_text
    assert "Keywords=Unifideck;Steam;DLsite;\n" in rhw_text
    assert "X-Unifideck-Managed=true\n" in rhw_text
    assert (rhw_file.stat().st_mode & 0o111) != 0

    bae_text = bae_file.read_text(encoding="utf-8")
    assert f"Icon={cover_file}\n" in bae_text
    assert "Exec=steam steam://rungameid/12332682691357966336\n" in bae_text

    # Idempotent on repeat run
    res2 = de.sync_desktop_entries(
        shortcuts,
        games_map,
        grid_dir=grid_dir,
        launcher_path=launcher,
        app_dir=app_dir,
        refresh_cache=False,
    )
    assert res2 == {"written": 0, "removed": 0}


def test_sync_desktop_entries_prunes_only_managed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pruning removes stale Unifideck entries but leaves native Steam and user files."""
    monkeypatch.setattr(de, "steam_exec_prefix", lambda: "steam")
    app_dir = tmp_path / "applications"
    app_dir.mkdir()

    steam_file = app_dir / "Balatro.desktop"
    steam_file.write_text("[Desktop Entry]\nName=Balatro\n", encoding="utf-8")

    unmanaged_lookalike = app_dir / "unifideck-999.desktop"
    unmanaged_lookalike.write_text("[Desktop Entry]\nName=Custom\n", encoding="utf-8")

    stale_managed = app_dir / "unifideck-2237725270.desktop"
    stale_managed.write_text(
        "[Desktop Entry]\nName=Old\nX-Unifideck-Managed=true\n",
        encoding="utf-8",
    )

    res = de.sync_desktop_entries(
        {"shortcuts": {}},
        {},
        app_dir=app_dir,
        refresh_cache=False,
    )
    assert res == {"written": 0, "removed": 1}
    assert not stale_managed.exists()
    assert steam_file.is_file()
    assert unmanaged_lookalike.is_file()


@pytest.mark.asyncio
async def test_shortcut_service_mark_installed_and_uninstalled_syncs_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ShortcutService creates a .desktop entry on install and deletes it on uninstall."""
    monkeypatch.setattr(de, "desktop_entries_supported", lambda: True)
    monkeypatch.setattr(de, "steam_exec_prefix", lambda: "steam")
    monkeypatch.setattr(de, "_refresh_desktop_cache", lambda _d: None)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    launcher = "/home/ryan/.local/share/unifideck/app/bin/unifideck-launcher"
    shortcuts_path = tmp_path / "config" / "shortcuts.vdf"
    shortcuts_path.parent.mkdir(parents=True)
    games_map_path = tmp_path / "data" / "games.map"
    games_map_path.parent.mkdir(parents=True)

    bus = EventBus()
    svc = ShortcutService(
        bus,
        str(shortcuts_path),
        str(games_map_path),
        launcher_path=launcher,
    )
    svc._shortcuts = {
        "shortcuts": {
            "0": _make_vdf_shortcut(
                appid=-2057242026,
                name="Red Hood's Woods (English)",
                launch_options="dlsite:RJ259845",
                launcher=launcher,
                installed=False,
            ),
        },
    }
    svc._shortcuts_loaded = True
    svc._games_map = {}
    svc._games_map_loaded = True
    await svc._save_all(sync_desktop=False)

    expected = tmp_path / "xdg" / "applications" / "unifideck-2237725270.desktop"
    assert not expected.exists()

    app_id = await svc.mark_installed(
        "dlsite", "RJ259845", "/games/rhw/English.exe", "/games/rhw",
    )
    assert app_id == -2057242026
    assert expected.is_file()
    assert "Icon=steam\n" in expected.read_text(encoding="utf-8")

    removed_id = await svc.mark_uninstalled("dlsite", "RJ259845")
    assert removed_id == -2057242026
    assert not expected.exists()
