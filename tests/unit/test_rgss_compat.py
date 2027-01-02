"""Tests for automatic RGSS (RPG Maker XP/VX/VX Ace) Direct3D no3d compat."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from unifideck.launcher.proton.handlers.generic import (
    _ensure_rgss_gdi_renderer,
    _is_rgss_game,
    _raw_exe_env,
)
from unifideck.launcher.proton.handlers.jp_compat import (
    find_newly_installed_exe,
    installer_scan_roots,
    is_windows_installer_exe,
    maybe_toast_dlsite_serial,
    needs_japanese_locale,
    promote_installed_exe,
    snapshot_prefix_exes,
)
from unifideck.services.shortcut.games_map import (
    GameMapEntry,
    format_games_map,
    parse_games_map,
)
from unifideck.stores.shared.install_markers import InstallMarkerStore


def _make_plan(
    exe_path: Path,
    prefix_path: Path,
    *,
    store: str = "dlsite",
    game_id: str = "100",
    env: dict[str, str] | None = None,
    env_overrides: dict[str, str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        context=SimpleNamespace(
            exe_path=exe_path,
            work_dir=exe_path.parent,
            store=store,
            game_id=game_id,
            game_key=f"{store}:{game_id}",
            env_overrides=dict(env_overrides or {}),
        ),
        prefix_path=prefix_path,
        env=dict(env or {}),
    )


def test_is_rgss_game_detects_rgss3a_archive(tmp_path):
    game_dir = tmp_path / "kingexit"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    assert _is_rgss_game(exe) is True


def test_is_rgss_game_detects_system_rgss_dll(tmp_path):
    game_dir = tmp_path / "vxgame"
    (game_dir / "System").mkdir(parents=True)
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "System" / "RGSS301.dll").write_bytes(b"MZ")

    assert _is_rgss_game(exe) is True


def test_is_rgss_game_ignores_non_rgss_titles(tmp_path):
    game_dir = tmp_path / "other"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "UnityPlayer.dll").write_bytes(b"MZ")

    assert _is_rgss_game(exe) is False


def test_ensure_rgss_gdi_renderer_writes_no3d_to_user_reg(tmp_path, monkeypatch):
    game_dir = tmp_path / "kingexit"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    prefix = tmp_path / "prefix"
    prefix.mkdir()
    user_reg = prefix / "user.reg"
    user_reg.write_text(
        "WINE REGISTRY Version 2\n\n"
        "[Software\\\\Wine\\\\DllOverrides] 12345\n"
        '"atiadlxx"="disabled"\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.generic.prefix_wine_pids",
        lambda _p: [],
    )

    _ensure_rgss_gdi_renderer(_make_plan(exe, prefix))  # type: ignore[arg-type]

    updated = user_reg.read_text(encoding="utf-8")
    assert "[Software\\\\Wine\\\\Direct3D]" in updated
    assert '"renderer"="no3d"' in updated
    assert '"atiadlxx"="disabled"' in updated


def test_ensure_rgss_gdi_renderer_preserves_existing_renderer(tmp_path, monkeypatch):
    game_dir = tmp_path / "kingexit"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    prefix = tmp_path / "prefix"
    prefix.mkdir()
    user_reg = prefix / "user.reg"
    original = (
        "WINE REGISTRY Version 2\n\n"
        "[Software\\\\Wine\\\\Direct3D] 12345\n"
        '"renderer"="gl"\n'
    )
    user_reg.write_text(original, encoding="utf-8")

    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.generic.prefix_wine_pids",
        lambda _p: [],
    )

    _ensure_rgss_gdi_renderer(_make_plan(exe, prefix))  # type: ignore[arg-type]

    assert user_reg.read_text(encoding="utf-8") == original


def test_ensure_rgss_gdi_renderer_skips_when_wineserver_alive(tmp_path, monkeypatch):
    game_dir = tmp_path / "kingexit"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    prefix = tmp_path / "prefix"
    prefix.mkdir()
    user_reg = prefix / "user.reg"
    original = "WINE REGISTRY Version 2\n"
    user_reg.write_text(original, encoding="utf-8")

    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.generic.prefix_wine_pids",
        lambda _p: [9999],
    )

    _ensure_rgss_gdi_renderer(_make_plan(exe, prefix))  # type: ignore[arg-type]

    assert user_reg.read_text(encoding="utf-8") == original


def test_raw_exe_env_disables_xalia_for_dlsite_jastusa_and_rgss(tmp_path):
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain_exe = plain_dir / "App.exe"
    plain_exe.write_bytes(b"MZ")

    rgss_dir = tmp_path / "rgss"
    rgss_dir.mkdir()
    rgss_exe = rgss_dir / "Game.exe"
    rgss_exe.write_bytes(b"MZ")
    (rgss_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    assert _raw_exe_env(_make_plan(plain_exe, tmp_path, store="dlsite"))["PROTON_USE_XALIA"] == "0"  # type: ignore[arg-type]
    assert _raw_exe_env(_make_plan(plain_exe, tmp_path, store="jastusa"))["PROTON_USE_XALIA"] == "0"  # type: ignore[arg-type]
    assert _raw_exe_env(_make_plan(rgss_exe, tmp_path, store="itch"))["PROTON_USE_XALIA"] == "0"  # type: ignore[arg-type]
    assert "PROTON_USE_XALIA" not in _raw_exe_env(_make_plan(plain_exe, tmp_path, store="itch"))  # type: ignore[arg-type]


def test_raw_exe_env_respects_explicit_xalia_override(tmp_path):
    game_dir = tmp_path / "kingexit"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")

    plan = _make_plan(exe, tmp_path, store="dlsite", env={"PROTON_USE_XALIA": "1"})
    assert _raw_exe_env(plan)["PROTON_USE_XALIA"] == "1"  # type: ignore[arg-type]


def test_jp_locale_detection_and_env_overrides(tmp_path):
    wolf_dir = tmp_path / "wolf"
    wolf_dir.mkdir()
    wolf_exe = wolf_dir / "Game.exe"
    wolf_exe.write_bytes(b"MZ")
    (wolf_dir / "Data.wolf").write_bytes(b"DX")
    assert needs_japanese_locale(wolf_exe, "itch") is True

    krkr_dir = tmp_path / "krkr"
    krkr_dir.mkdir()
    krkr_exe = krkr_dir / "vn.exe"
    krkr_exe.write_bytes(b"MZ")
    (krkr_dir / "data.xp3").write_bytes(b"XP3")
    assert needs_japanese_locale(krkr_exe, "jastusa") is True

    jp_dir = tmp_path / "dlsite_jp"
    jp_dir.mkdir()
    jp_exe = jp_dir / "App.exe"
    jp_exe.write_bytes(b"MZ")
    (jp_dir / "説明書.txt").write_text("hi", encoding="utf-8")
    assert needs_japanese_locale(jp_exe, "dlsite") is True
    assert needs_japanese_locale(jp_exe, "itch") is False

    # Applies ja_JP.UTF-8 even when host env had LANG=en_US.UTF-8
    env = _raw_exe_env(
        _make_plan(wolf_exe, tmp_path, store="dlsite", env={"LANG": "en_US.UTF-8"}),  # type: ignore[arg-type]
    )
    assert env["LANG"] == "ja_JP.UTF-8"
    assert env["LC_ALL"] == "ja_JP.UTF-8"

    # Opt-out via UNIFIDECK_JA_LOCALE=0
    env_off = _raw_exe_env(
        _make_plan(
            wolf_exe, tmp_path, store="dlsite",
            env={"LANG": "en_US.UTF-8"},
            env_overrides={"UNIFIDECK_JA_LOCALE": "0"},
        ),  # type: ignore[arg-type]
    )
    assert env_off["LANG"] == "en_US.UTF-8"

    # Explicit user LANG override wins
    env_custom = _raw_exe_env(
        _make_plan(
            wolf_exe, tmp_path, store="dlsite",
            env={"LANG": "fr_FR.UTF-8"},
            env_overrides={"LANG": "fr_FR.UTF-8"},
        ),  # type: ignore[arg-type]
    )
    assert env_custom["LANG"] == "fr_FR.UTF-8"


def test_dlsite_and_dmm_force_japanese_locale_without_engine_signals(tmp_path):
    for store in ("dlsite", "dmm"):
        game_dir = tmp_path / f"{store}_plain"
        game_dir.mkdir()
        exe = game_dir / "Game.exe"
        exe.write_bytes(b"MZ")
        assert needs_japanese_locale(exe, store) is False
        env = _raw_exe_env(
            _make_plan(exe, tmp_path, store=store, env={"LANG": "en_US.UTF-8"}),  # type: ignore[arg-type]
        )
        assert env["LANG"] == "ja_JP.UTF-8"
        assert env["LC_ALL"] == "ja_JP.UTF-8"

    other_dir = tmp_path / "itch_plain"
    other_dir.mkdir()
    other_exe = other_dir / "Game.exe"
    other_exe.write_bytes(b"MZ")
    env_other = _raw_exe_env(
        _make_plan(other_exe, tmp_path, store="itch", env={"LANG": "en_US.UTF-8"}),  # type: ignore[arg-type]
    )
    assert env_other["LANG"] == "en_US.UTF-8"
    assert "LC_ALL" not in env_other


def test_windows_installer_promotion_updates_marker_and_games_map(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))

    game_dir = tmp_path / "Games" / "SchoolDays"
    game_dir.mkdir(parents=True)
    setup_exe = game_dir / "SchoolDays_Setup.exe"
    setup_exe.write_bytes(b"MZ")

    prefix = tmp_path / "prefix"
    pf = prefix / "drive_c" / "Program Files (x86)"
    pf.mkdir(parents=True)
    (pf / "ExistingTool.exe").write_bytes(b"MZ")

    assert is_windows_installer_exe(setup_exe, "jastusa") is True
    assert is_windows_installer_exe(game_dir / "Game.exe", "jastusa") is False
    assert is_windows_installer_exe(setup_exe, "epic") is False

    plan = _make_plan(setup_exe, prefix, store="jastusa", game_id="13")
    roots = installer_scan_roots(plan)  # type: ignore[arg-type]
    before = snapshot_prefix_exes(roots)

    # Simulate the Windows installer creating the game + uninstaller inside Program Files (x86)
    installed_dir = pf / "School Days HQ"
    installed_dir.mkdir()
    (installed_dir / "unins000.exe").write_bytes(b"MZ" + b"\x00" * 5000)
    real_exe = installed_dir / "SchoolDays.exe"
    real_exe.write_bytes(b"MZ" + b"\x00" * 2048)

    new_exe = find_newly_installed_exe(roots, before)
    assert new_exe == real_exe.resolve()

    # Seed install marker + games.map
    markers = InstallMarkerStore("jastusa_installed")
    markers.save("13", {"title": "School Days HQ", "install_path": str(game_dir), "exe_path": str(setup_exe)})
    map_path = tmp_path / ".local" / "share" / "unifideck" / "games.map"
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text(
        format_games_map({"jastusa:13": GameMapEntry(exe=str(setup_exe), work_dir=str(game_dir), app_id=-12345)}),
        encoding="utf-8",
    )

    toasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.jp_compat.launcher_toast",
        lambda key, **kw: toasts.append((key, kw)),
    )

    assert promote_installed_exe(plan, new_exe) is True  # type: ignore[arg-type]
    assert markers.load("13")["exe_path"] == str(real_exe.resolve())  # type: ignore[index]
    reloaded_map = parse_games_map(map_path.read_text(encoding="utf-8"))
    assert reloaded_map["jastusa:13"].exe == str(real_exe.resolve())
    assert reloaded_map["jastusa:13"].app_id == -12345
    assert toasts and toasts[0][0] == "toasts.launcher.installerPromoted"


def test_maybe_toast_dlsite_serial_reads_and_emits_toast(tmp_path, monkeypatch):
    game_dir = tmp_path / "VJ123"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / ".unifideck_serial.txt").write_text("シリアル番号: ABCD-1234-EFGH\n", encoding="utf-8")

    toasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.jp_compat.launcher_toast",
        lambda key, **kw: toasts.append((key, kw)),
    )

    plan = _make_plan(exe, tmp_path, store="dlsite", game_id="VJ123")
    maybe_toast_dlsite_serial(plan)  # type: ignore[arg-type]
    assert len(toasts) == 1
    assert toasts[0][0] == "toasts.dlsite.serialReminder"
    assert toasts[0][1]["i18n_title_key"] == "toasts.header.dlsite"
    assert toasts[0][1]["i18n_params"] == {"serial": "ABCD-1234-EFGH"}


def test_ensure_jp_font_links_seeds_replacements_and_links_font(tmp_path, monkeypatch):
    from unifideck.launcher.proton.handlers.jp_compat import ensure_jp_font_links

    game_dir = tmp_path / "vn"
    game_dir.mkdir()
    exe = game_dir / "Game.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "data.xp3").write_bytes(b"XP3")

    prefix = tmp_path / "pfx"
    fonts_dir = prefix / "drive_c" / "windows" / "Fonts"
    fonts_dir.mkdir(parents=True)
    (prefix / "user.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")

    fake_font = tmp_path / "NotoSansCJK-Regular.ttc"
    fake_font.write_bytes(b"OTTO")

    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.jp_compat.find_host_jp_font",
        lambda: (fake_font, "Noto Sans CJK JP"),
    )
    monkeypatch.setattr(
        "unifideck.launcher.proton.handlers.jp_compat.prefix_wine_pids",
        lambda _p: set(),
    )

    plan = _make_plan(exe, prefix, store="dlsite", game_id="RJ999")
    assert ensure_jp_font_links(plan) is True  # type: ignore[arg-type]
    # Second call is a no-op because all font replacements already exist.
    assert ensure_jp_font_links(plan) is False  # type: ignore[arg-type]

    reg_text = (prefix / "user.reg").read_text(encoding="utf-8")
    assert '"MS Gothic"="Noto Sans CJK JP"' in reg_text
    assert '"Meiryo"="Noto Sans CJK JP"' in reg_text
    assert (fonts_dir / "NotoSansCJK-Regular.ttc").exists()

