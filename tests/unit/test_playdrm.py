"""PlayDRM dedrm wrapper and launcher registry bridge."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.launcher.proton.handlers.dlsite import ensure_playdrm_registry
from unifideck.stores.dlsite.api import DlsiteApiClient
from unifideck.stores.dlsite.install import DlsiteInstaller
from unifideck.stores.shared.playdrm import (
    PLAYDRM_META_NAME,
    parse_setup_ini_registry,
    remove_playdrm_for_launch,
)

_FAKE_HELPER = r"""#!{python}
import json
import shutil
import sys
from pathlib import Path

base = Path(__file__).resolve().parent
source = Path(sys.argv[1])
mapping = json.loads((base / "map.json").read_text(encoding="utf-8"))
entry = mapping.get(source.name)
if entry is None:
    print("not an Enigma executable", file=sys.stderr)
    sys.exit(1)
unpack = Path("unpack")
unpack.mkdir(exist_ok=True)
shutil.copyfile(base / entry["out"], unpack / source.name)
for rel, fixture in entry.get("files", {{}}).items():
    target = unpack / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base / fixture, target)
"""

_SETUP_INI = """;Setup.ini 設定ファイル
#ident   = "alicesoft setup.ini version 2"
#title   = "闘神都市III"
#srcdir  = "GAMEDATA"
#dstdir  = "AliceSoft\\闘神都市III"
#regdir  = "Software\\AliceSoftGames\\DLToushin3"
#registry {
    ALK01     = "%dstdir%AliceLogo3.alk"
    Data      = "%dstdir%Data"
    Execute   = "%dstdir%startup.exe"
}
"""

_PLAYPACKAGE = {
    "name": "PlayDRM",
    "playdrm": {
        "licenseTitle": "闘神都市III 廉価版",
        "licenseId": "alicesoft.toushintosi3",
        "execPath": "Toushin3.exe",
        "execOnline": False,
    },
}


def _make_helper(tmp_path: Path, entries: dict[str, dict[str, Any]], fixtures: dict[str, bytes]) -> Path:
    tool = tmp_path / "tool"
    tool.mkdir()
    helper = tool / "enigma-rs"
    helper.write_text(_FAKE_HELPER.format(python=sys.executable), encoding="utf-8")
    helper.chmod(0o755)
    mapping: dict[str, Any] = {}
    for key, spec in entries.items():
        out_name = spec["out"]
        (tool / out_name).write_bytes(fixtures[out_name])
        files: dict[str, str] = {}
        for rel, fixture_name in spec.get("files", {}).items():
            (tool / fixture_name).write_bytes(fixtures[fixture_name])
            files[rel] = fixture_name
        mapping[key] = {"out": out_name, "files": files}
    (tool / "map.json").write_text(json.dumps(mapping), encoding="utf-8")
    return helper


def _playdrm_fixtures(tmp_path: Path, extra_playdrm: bool = True) -> tuple[Path, Path, Path, Path]:
    fixtures: dict[str, bytes] = {
        "launcher.bin": b"UNPACKED-LAUNCHER",
        "main.bin": b"UNPACKED-MAIN",
        "package.json": json.dumps(
            _PLAYPACKAGE if extra_playdrm else {"name": "PlainEnigma"},
        ).encode("utf-8"),
        "evb_main.txt": b"embedded main file",
        "evb_launcher.txt": b"launcher asset",
    }
    helper = _make_helper(
        tmp_path,
        {
            "startup.exe": {
                "out": "launcher.bin",
                "files": {"package.json": "package.json", "src/asset.txt": "evb_launcher.txt"},
            },
            "Toushin3.exe": {
                "out": "main.bin",
                "files": {"Data/embedded.txt": "evb_main.txt"},
            },
        },
        fixtures,
    )
    game = tmp_path / "game"
    package_dir = game / "闘神都市III"
    gamedata = package_dir / "GAMEDATA"
    gamedata.mkdir(parents=True)
    (package_dir / "Setup.ini").write_bytes(_SETUP_INI.encode("cp932"))
    launcher = gamedata / "startup.exe"
    launcher.write_bytes(b"PROTECTED-LAUNCHER")
    main_exe = gamedata / "Toushin3.exe"
    main_exe.write_bytes(b"PROTECTED-MAIN")
    main_exe.chmod(0o640)
    return helper, launcher, main_exe, game


def test_remove_playdrm_unpacks_main_exe_and_writes_setup_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper, launcher, main_exe, game = _playdrm_fixtures(tmp_path)
    monkeypatch.setenv("UNIFIDECK_ENIGMA_RS", str(helper))

    result = remove_playdrm_for_launch(game, launcher)

    assert result.removed is True
    assert result.exe_path == str(main_exe.resolve())
    assert result.launcher == str(launcher.resolve())
    assert result.license_id == "alicesoft.toushintosi3"
    assert result.license_title == "闘神都市III 廉価版"
    assert result.original_exe == str(main_exe.with_name("Toushin3.exe.playdrm"))
    assert main_exe.read_bytes() == b"UNPACKED-MAIN"
    assert main_exe.stat().st_mode & 0o777 == 0o640
    assert Path(result.original_exe).read_bytes() == b"PROTECTED-MAIN"
    assert launcher.read_bytes() == b"PROTECTED-LAUNCHER"
    assert (main_exe.parent / "Data" / "embedded.txt").read_bytes() == b"embedded main file"
    assert result.unpacked_files == ("Data/embedded.txt",)
    assert result.marker_fields()["playdrm_removed"] is True
    assert result.marker_fields()["playdrm_license_id"] == "alicesoft.toushintosi3"
    metadata = json.loads((main_exe.parent / PLAYDRM_META_NAME).read_text(encoding="utf-8"))
    assert metadata["registry_root"] == "Software\\AliceSoftGames\\DLToushin3"
    assert metadata["registry"]["ALK01"].startswith("Z:")
    assert metadata["registry"]["ALK01"].endswith("\\GAMEDATA\\AliceLogo3.alk")
    assert metadata["setup_ini"] == "闘神都市III/Setup.ini"


def test_remove_playdrm_leaves_non_playdrm_package_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper, launcher, main_exe, game = _playdrm_fixtures(tmp_path, extra_playdrm=False)
    monkeypatch.setenv("UNIFIDECK_ENIGMA_RS", str(helper))

    result = remove_playdrm_for_launch(game, launcher)

    assert result.removed is False
    assert result.exe_path == str(launcher)
    assert result.marker_fields() == {}
    assert main_exe.read_bytes() == b"PROTECTED-MAIN"
    assert not main_exe.with_name("Toushin3.exe.playdrm").exists()
    assert not (main_exe.parent / PLAYDRM_META_NAME).exists()


def test_remove_playdrm_helper_failure_keeps_launch_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper, launcher, main_exe, game = _playdrm_fixtures(tmp_path)
    mapping = json.loads((helper.parent / "map.json").read_text(encoding="utf-8"))
    mapping.pop("Toushin3.exe")
    (helper.parent / "map.json").write_text(json.dumps(mapping), encoding="utf-8")
    monkeypatch.setenv("UNIFIDECK_ENIGMA_RS", str(helper))

    result = remove_playdrm_for_launch(game, launcher)

    assert result.removed is False
    assert result.exe_path == str(launcher)
    assert result.license_id == "alicesoft.toushintosi3"
    assert "could not unpack" in result.reason
    assert main_exe.read_bytes() == b"PROTECTED-MAIN"
    assert launcher.read_bytes() == b"PROTECTED-LAUNCHER"


def test_remove_playdrm_missing_helper_is_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _helper, launcher, _main_exe, game = _playdrm_fixtures(tmp_path)
    monkeypatch.setenv("UNIFIDECK_ENIGMA_RS", str(tmp_path / "missing-helper"))

    result = remove_playdrm_for_launch(game, launcher)

    assert result.removed is False
    assert result.exe_path == str(launcher)
    assert "not found" in result.reason


def test_parse_setup_ini_registry_resolves_placeholders(tmp_path: Path) -> None:
    package_dir = tmp_path / "闘神都市III"
    (package_dir / "GAMEDATA").mkdir(parents=True)
    ini = package_dir / "Setup.ini"
    ini.write_bytes(_SETUP_INI.encode("cp932"))

    parsed = parse_setup_ini_registry(ini)

    assert parsed is not None
    assert parsed["regdir"] == "Software\\AliceSoftGames\\DLToushin3"
    assert parsed["registry"]["Execute"].endswith("\\GAMEDATA\\startup.exe")
    assert parsed["registry"]["ALK01"].startswith("Z:")


@pytest.mark.asyncio
async def test_dlsite_installer_uses_playdrm_unpacked_exe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    helper, _launcher, _main, _game = _playdrm_fixtures(tmp_path)
    monkeypatch.setenv("UNIFIDECK_ENIGMA_RS", str(helper))
    archive = tmp_path / "VJ004564.zip"
    pe_prefix = b"MZ" + b"\0" * 62
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("闘神都市III/Setup.ini", _SETUP_INI.encode("cp932"))
        zf.writestr("闘神都市III/GAMEDATA/startup.exe", pe_prefix + b"LAUNCHER")
        zf.writestr("闘神都市III/GAMEDATA/Toushin3.exe", pe_prefix + b"MAIN")
    installer = DlsiteInstaller(
        api=MagicMock(spec=DlsiteApiClient),
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        work_lookup=lambda _gid: {"title": "PlayDRM Game"},
    )

    result = await installer.install_game(
        "VJ004564",
        install_path=str(tmp_path / "Games"),
        local_archive=str(archive),
    )

    assert result.success is True, result.error
    exe = Path(result.metadata["exe_path"])
    assert exe.name == "Toushin3.exe"
    assert exe.read_bytes() == b"UNPACKED-MAIN"  # noqa: ASYNC240
    assert exe.with_name("Toushin3.exe.playdrm").read_bytes() == pe_prefix + b"MAIN"
    assert result.metadata["playdrm_removed"] is True
    assert result.metadata["playdrm_license_id"] == "alicesoft.toushintosi3"
    marker = installer.get_install_info("VJ004564")
    assert marker is not None
    assert marker["exe_path"] == str(exe)
    assert marker["playdrm_removed"] is True
    assert Path(marker["playdrm_setup_file"]).is_file()  # noqa: ASYNC240


@pytest.mark.asyncio
async def test_dlsite_launch_applies_playdrm_registry_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_dir = tmp_path / "Game" / "GAMEDATA"
    game_dir.mkdir(parents=True)
    exe = game_dir / "Toushin3.exe"
    exe.write_bytes(b"MZ")
    metadata = {
        "schema": 1,
        "registry_root": "Software\\AliceSoftGames\\DLToushin3",
        "registry": {
            "ALK01": "Z:\\home\\ryan\\Game\\GAMEDATA\\AliceLogo3.alk",
            "狭い": "値",
        },
    }
    (game_dir / PLAYDRM_META_NAME).write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    prefix = tmp_path / "prefix"
    (prefix / "drive_c" / "windows" / "temp").mkdir(parents=True)
    plan = SimpleNamespace(
        context=SimpleNamespace(exe_path=exe, game_key="dlsite:VJ004564", store="dlsite"),
        prefix_path=prefix,
    )
    reg = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "unifideck.launcher.proton.infrastructure.setup_run.run_setup_exe",
        reg,
    )

    assert await ensure_playdrm_registry(plan) is True  # type: ignore[arg-type]
    assert await ensure_playdrm_registry(plan) is True  # type: ignore[arg-type]

    assert reg.await_count == 1
    args = reg.await_args
    assert args.args[1:] == ("regedit", ["/S", "C:\\windows\\temp\\unifideck-playdrm.reg"])
    assert args.kwargs == {"timeout_s": 30, "label": "playdrm_registry"}
    reg_file = prefix / "drive_c" / "windows" / "temp" / "unifideck-playdrm.reg"
    text = reg_file.read_bytes().decode("utf-16")
    assert "HKEY_CURRENT_USER\\Software\\AliceSoftGames\\DLToushin3" in text
    assert "Z:\\\\home\\\\ryan\\\\Game\\\\GAMEDATA\\\\AliceLogo3.alk" in text
    assert '"狭い"="値"' in text
    marker = prefix / ".unifideck_playdrm_setup"
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").strip()
