"""Tests for automatic RGSS (RPG Maker XP/VX/VX Ace) Direct3D no3d compat."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from unifideck.launcher.proton.handlers.generic import (
    _ensure_rgss_gdi_renderer,
    _is_rgss_game,
)


def _make_plan(exe_path: Path, prefix_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        context=SimpleNamespace(exe_path=exe_path),
        prefix_path=prefix_path,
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
