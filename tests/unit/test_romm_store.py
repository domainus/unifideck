"""Comprehensive unit tests for native RomM + headless EmuDeck support."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.launcher.emulation.emudeck import (
    EmuDeckManager,
    read_emudeck_paths,
)
from unifideck.launcher.emulation.platforms import resolve_platform_spec
from unifideck.launcher.emulation.routing import resolve_emulation_launch
from unifideck.launcher.types.context import LaunchContext, RuntimeState
from unifideck.services.cloud_save.romm_strategy import RommCloudSaveStrategy
from unifideck.services.launcher.emulation_game import run_emulation_game
from unifideck.stores.romm.api import (
    RommApiClient,
    build_auth_headers,
    firmware_download_url,
    normalize_server_url,
    resolve_asset_url,
    rom_download_url,
)
from unifideck.stores.romm.auth import RommAuth, load_romm_artwork_headers
from unifideck.stores.romm.bios import ensure_platform_firmware
from unifideck.stores.romm.install import RommInstaller, _select_rom_file
from unifideck.stores.romm.library import RommLibraryReader


def test_romm_url_and_auth_helpers() -> None:
    assert normalize_server_url("172.16.0.149:8098/") == "http://172.16.0.149:8098"
    assert normalize_server_url("https://romm.local/") == "https://romm.local"
    with pytest.raises(ValueError, match="required"):
        normalize_server_url("   ")

    bearer = build_auth_headers(api_token="rmm_secret123")
    assert bearer["Authorization"] == "Bearer rmm_secret123"
    basic = build_auth_headers(username="ryan", password="pw")
    assert basic["Authorization"].startswith("Basic ")

    assert resolve_asset_url("http://romm:8098", "/assets/romm/c.png") == "http://romm:8098/assets/romm/c.png"
    assert resolve_asset_url("http://romm:8098", "https://cdn.test/a.png") == "https://cdn.test/a.png"
    assert rom_download_url("http://romm:8098", 42, "Super Mario.sfc").endswith("/api/roms/42/content/Super%20Mario.sfc")
    assert firmware_download_url("http://romm:8098", 7, "scph5501.bin").endswith("/api/firmware/7/content/scph5501.bin")


def test_platform_spec_resolution() -> None:
    snes = resolve_platform_spec("snes")
    assert snes is not None
    assert snes.emulator_id == "retroarch"
    assert snes.retroarch_core == "bsnes_libretro.so"
    assert snes.keep_archive is True

    ps2 = resolve_platform_spec("ps2")
    assert ps2 is not None
    assert ps2.emulator_id == "pcsx2"
    assert ps2.emudeck_prefix == "PCSX2QT"
    assert ps2.launcher_script == "pcsx2-qt.sh"
    assert ps2.keep_archive is False

    gc = resolve_platform_spec("gamecube")
    assert gc is not None and gc.emulator_id == "dolphin" and gc.rom_subdir == "gc"

    dos = resolve_platform_spec("dos")
    assert dos is not None and dos.emulator_id == "retroarch" and dos.retroarch_core == "dosbox_pure_libretro.so"

    pc = resolve_platform_spec("win")
    assert pc is not None and pc.is_pc is True

    assert resolve_platform_spec("unknown-console-xyz") is None


@pytest.mark.asyncio
async def test_romm_auth_pairing_code_persists_token_0600(tmp_path: Path) -> None:
    api = MagicMock(spec=RommApiClient)
    api.get_heartbeat = AsyncMock(return_value={"SYSTEM": {"VERSION": "5.5.2"}})
    api.exchange_pairing_code = AsyncMock(return_value="rmm_paired_token_xyz")
    api.get_platforms = AsyncMock(return_value=[{"id": 1, "slug": "snes"}])

    cfg_path = tmp_path / "romm_config.json"
    auth = RommAuth(api, config_file=str(cfg_path))
    res = await auth.start_auth(
        server_url="http://172.16.0.149:8098",
        auth_mode="pairing",
        pairing_code="ABCD-1234",
        verify_ssl=False,
    )
    assert res.success is True
    assert auth.is_authenticated() is True
    assert auth.api_token == "rmm_paired_token_xyz"
    assert auth.server_version == "5.5.2"
    assert (cfg_path.stat().st_mode & 0o777) == 0o600
    assert load_romm_artwork_headers(str(cfg_path))["Authorization"] == "Bearer rmm_paired_token_xyz"

    logout_res = await auth.logout()
    assert logout_res.success is True
    assert not cfg_path.exists()
    assert auth.is_authenticated() is False


@pytest.mark.asyncio
async def test_emudeck_manager_preserves_existing_settings_and_installs_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_dir = tmp_path / "emudeck_cfg"
    emu_dir = tmp_path / "CustomEmulation"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "settings.sh").write_text(
        f'emulationPath="{emu_dir}"\nromsPath="$emulationPath/roms"\nbiosPath="$emulationPath/bios"\n',
        encoding="utf-8",
    )
    # Existing settings.sh is respected verbatim.
    parsed = read_emudeck_paths(config_dir=cfg_dir)
    assert parsed.emulation_dir == emu_dir
    assert parsed.roms_dir == emu_dir / "roms"
    assert parsed.bios_dir == emu_dir / "bios"

    # Simulate cloned backend.
    all_sh = cfg_dir / "backend" / "functions" / "all.sh"
    all_sh.parent.mkdir(parents=True)
    all_sh.write_text("# mock all.sh\n", encoding="utf-8")

    mgr = EmuDeckManager(config_dir=cfg_dir)
    ps2_spec = resolve_platform_spec("ps2")
    assert ps2_spec is not None
    assert not mgr.is_emulator_ready(ps2_spec)

    calls: list[str] = []

    async def _fake_run(bash_body: str, *, paths: Any) -> tuple[int, str]:
        calls.append(bash_body)
        launcher = paths.launchers_dir / ps2_spec.launcher_script
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        return 0, "ok"

    monkeypatch.setattr(mgr, "_run_emudeck_script", _fake_run)
    launcher = await mgr.ensure_emulator(ps2_spec)
    assert launcher.is_file()
    assert len(calls) == 1
    assert "PCSX2QT_install && PCSX2QT_init" in calls[0]
    assert mgr.is_emulator_ready(ps2_spec)

    # Second call is an instant no-op.
    await mgr.ensure_emulator(ps2_spec)
    assert len(calls) == 1

    argv = mgr.build_launch_argv(ps2_spec, emu_dir / "roms" / "ps2" / "FFX.chd")
    assert argv == [str(launcher), "-batch", "-fullscreen", str(emu_dir / "roms" / "ps2" / "FFX.chd")]


@pytest.mark.asyncio
async def test_ensure_platform_firmware_downloads_missing_and_skips_verified(tmp_path: Path) -> None:
    bios_root = tmp_path / "bios"
    existing_data = b"BIOS_BYTES_EXISTING"
    existing_md5 = hashlib.md5(existing_data, usedforsecurity=False).hexdigest()
    (bios_root / "dc").mkdir(parents=True)
    (bios_root / "dc" / "dc_boot.bin").write_bytes(existing_data)

    api = MagicMock(spec=RommApiClient)
    api.get_firmware = AsyncMock(return_value=[
        {
            "id": 1,
            "file_name": "dc_boot.bin",
            "file_size_bytes": len(existing_data),
            "md5_hash": existing_md5,
            "missing_from_fs": False,
        },
        {
            "id": 2,
            "file_name": "dc_flash.bin",
            "file_size_bytes": 128,
            "md5_hash": "",
            "missing_from_fs": False,
        },
        {
            "id": 3,
            "file_name": "../escape.bin",
            "file_size_bytes": 10,
            "missing_from_fs": False,
        },
    ])

    async def _fake_dl(_url: str, dest: Path, **_kwargs: Any) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"FLASH_DATA")
        return dest

    api.download_to_file = AsyncMock(side_effect=_fake_dl)
    auth = MagicMock(spec=RommAuth)
    auth.is_authenticated.return_value = True
    auth.server_url = "http://romm:8098"
    auth.verify_ssl = False
    auth.auth_headers.return_value = {"Authorization": "Bearer rmm_test"}

    dc_spec = resolve_platform_spec("dreamcast")
    assert dc_spec is not None
    downloaded = await ensure_platform_firmware(
        api, auth, platform_id=9, spec=dc_spec, bios_root=bios_root,
    )
    assert downloaded == [bios_root / "dc" / "dc_flash.bin"]
    assert (bios_root / "dc" / "dc_flash.bin").read_bytes() == b"FLASH_DATA"
    api.download_to_file.assert_awaited_once()


@pytest.mark.asyncio
async def test_romm_library_reader_and_emulated_install_and_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = MagicMock(spec=RommApiClient)
    api.get_platforms = AsyncMock(return_value=[
        {"id": 1, "slug": "psx", "fs_slug": "psx", "display_name": "PlayStation"},
        {"id": 2, "slug": "snes", "fs_slug": "snes", "display_name": "SNES"},
    ])
    api.get_roms = AsyncMock(return_value=[
        {
            "id": 101,
            "platform_id": 1,
            "platform_slug": "psx",
            "platform_fs_slug": "psx",
            "name": "Symphony of the Night",
            "fs_name": "sotn.zip",
            "fs_size_bytes": 4096,
            "summary": "Classic Metroidvania.",
            "url_cover": "/assets/romm/sotn.png",
            "metadatum": {"genres": ["Action", "RPG"], "companies": ["Konami"], "first_release_date": 858816000000},
        },
        {
            "id": 102,
            "platform_id": 2,
            "platform_slug": "snes",
            "platform_fs_slug": "snes",
            "name": "Chrono Trigger",
            "fs_name": "Chrono Trigger.zip",
            "fs_size_bytes": 2048,
        },
    ])
    api.get_firmware = AsyncMock(return_value=[])

    auth = MagicMock(spec=RommAuth)
    auth.is_authenticated.return_value = True
    auth.server_url = "http://romm:8098"
    auth.verify_ssl = False
    auth.auth_headers.return_value = {"Authorization": "Bearer rmm_tok"}

    emudeck = EmuDeckManager(
        config_dir=tmp_path / "emudeck",
        default_emulation_dir=tmp_path / "Emulation",
    )
    emudeck.ensure_emulator = AsyncMock(return_value=tmp_path / "Emulation/tools/launchers/duckstation.sh")  # type: ignore[method-assign]

    installed_store: dict[str, dict[str, Any]] = {}
    reader = RommLibraryReader(
        api=api,
        auth=auth,
        installed_loader=lambda: installed_store,
        meta_cache_file=str(tmp_path / "romm_meta.json"),
    )
    games = await reader.get_library()
    assert [g.title for g in games] == ["Symphony of the Night", "Chrono Trigger"]
    assert games[0].icon_url == "http://romm:8098/assets/romm/sotn.png"
    assert games[0].metadata["developer"] == "Konami"
    assert games[0].metadata["release_date"] == "1997-03-20"
    assert games[0].metadata["is_emulated"] is True

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    # Test multi-file archive extraction (PS1 -> keep_archive=False -> picks .cue over .bin).
    installer = RommInstaller(
        api=api,
        auth=auth,
        emudeck=emudeck,
        default_pc_root=str(tmp_path / "PCGames"),
        download_dir=str(tmp_path / "downloads"),
        game_lookup=reader.get_cached_game,
        library_refresher=reader.get_library,
    )

    async def _fake_download(meta: dict[str, Any], *, staging: Path, progress_callback: Any) -> Path:
        del progress_callback
        staging.mkdir(parents=True, exist_ok=True)
        dest = staging / str(meta["fs_name"])
        if meta["id"] == "101":
            with zipfile.ZipFile(dest, "w") as zf:
                zf.writestr("track01.bin", b"\x00" * 64)
                zf.writestr("sotn.cue", b'FILE "track01.bin" BINARY\n')
        else:
            dest.write_bytes(b"SNES_ZIP_ROM")
        return dest

    monkeypatch.setattr(installer, "_download_rom_artifact", _fake_download)

    res_ps1 = await installer.install_game("101")
    assert res_ps1.success is True
    ps1_exe = str((res_ps1.metadata or {}).get("exe_path") or "")
    assert ps1_exe.endswith("sotn.cue")
    assert Path(ps1_exe).is_file()

    # Test single-file keep_archive install (SNES -> kept as .zip in roms/snes/).
    res_snes = await installer.install_game("102")
    assert res_snes.success is True
    snes_exe = str((res_snes.metadata or {}).get("exe_path") or "")
    assert snes_exe == str(tmp_path / "Emulation" / "roms" / "snes" / "Chrono Trigger.zip")
    assert Path(snes_exe).is_file()

    # Routing resolves emulated RomM marker cleanly (stdlib-only).
    routed = resolve_emulation_launch("101")
    assert routed is not None
    assert routed.spec.emulator_id == "duckstation"
    assert routed.rom_path.name == "sotn.cue"

    # Uninstalling single-file SNES ROM deletes ONLY that file, preserving roms/snes/.
    un_res = await installer.uninstall_game("102")
    assert un_res.success is True
    assert not (tmp_path / "Emulation" / "roms" / "snes" / "Chrono Trigger.zip").exists()
    assert (tmp_path / "Emulation" / "roms" / "snes").is_dir()

    # _select_rom_file respects extension priority (.m3u > .chd > .cue).
    disc_dir = tmp_path / "discs"
    disc_dir.mkdir()
    (disc_dir / "disc1.bin").write_bytes(b"x" * 100)
    (disc_dir / "disc1.cue").write_bytes(b"cue")
    (disc_dir / "game.m3u").write_bytes(b"disc1.cue")
    psx_spec = resolve_platform_spec("psx")
    assert psx_spec is not None
    assert _select_rom_file(disc_dir, psx_spec).name == "game.m3u"


@pytest.mark.asyncio
async def test_emulation_game_runner_syncs_saves_and_launches_emudeck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rom_file = tmp_path / "Super Metroid.sfc"
    rom_file.write_bytes(b"ROM")
    launcher_sh = tmp_path / "Emulation" / "tools" / "launchers" / "retroarch.sh"
    launcher_sh.parent.mkdir(parents=True)
    launcher_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    launcher_sh.chmod(0o755)

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    markers_dir = tmp_path / "xdg" / "unifideck" / "romm_installed"
    markers_dir.mkdir(parents=True)
    (markers_dir / "55.json").write_text(json.dumps({
        "rom_id": "55",
        "install_path": str(tmp_path),
        "exe_path": str(rom_file),
        "platform_slug": "snes",
        "platform_fs_slug": "snes",
        "is_emulated": True,
    }), encoding="utf-8")

    monkeypatch.setattr(
        "unifideck.services.launcher.emulation_game.EmuDeckManager",
        lambda: EmuDeckManager(config_dir=tmp_path / "cfg", default_emulation_dir=tmp_path / "Emulation"),
    )
    monkeypatch.setattr(
        "unifideck.launcher.emulation.emudeck.find_retroarch_core",
        lambda core: tmp_path / core,
    )
    (tmp_path / "bsnes_libretro.so").write_bytes(b"core")

    spawned_argv: list[list[str]] = []

    async def _fake_spawn(_svc: Any, argv: list[str], **_kwargs: Any) -> int:
        spawned_argv.append(argv)
        return 0

    monkeypatch.setattr("unifideck.services.launcher.emulation_game._spawn_and_wait", _fake_spawn)

    bus = MagicMock(emit=AsyncMock())
    cloud = MagicMock(sync_down=AsyncMock(return_value=True), sync_up=AsyncMock(return_value=True))
    svc = SimpleNamespace(_bus=bus, _cloud_svc=cloud, _active_subprocess=None)
    ctx = LaunchContext(
        store="romm",
        game_id="55",
        exe_path=rom_file,
        work_dir=tmp_path,
        plugin_dir=tmp_path,
        launch_backend="emulation",
    )
    state = RuntimeState()

    res = await run_emulation_game(svc, ctx, state)  # type: ignore[arg-type]
    assert res.success is True
    cloud.sync_down.assert_awaited_once_with("romm", "55")
    cloud.sync_up.assert_awaited_once_with("romm", "55")
    assert spawned_argv == [[str(launcher_sh), "-L", str(tmp_path / "bsnes_libretro.so"), "-f", str(rom_file)]]


@pytest.mark.asyncio
async def test_romm_cloud_save_strategy_pull_and_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_file = tmp_path / "romm_config.json"
    cfg_file.write_text(json.dumps({
        "server_url": "http://romm:8098",
        "api_token": "rmm_test",
        "verify_ssl": False,
    }), encoding="utf-8")

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    markers_dir = tmp_path / "xdg" / "unifideck" / "romm_installed"
    markers_dir.mkdir(parents=True)
    (markers_dir / "88.json").write_text(json.dumps({
        "rom_id": "88",
        "exe_path": str(tmp_path / "Emulation/roms/snes/EarthBound.sfc"),
        "platform_slug": "snes",
        "platform_fs_slug": "snes",
        "emulator_id": "retroarch",
        "is_emulated": True,
    }), encoding="utf-8")

    saves_dir = tmp_path / "Emulation" / "saves" / "retroarch" / "saves"
    saves_dir.mkdir(parents=True)

    monkeypatch.setattr(
        "unifideck.services.cloud_save.romm_strategy.read_emudeck_paths",
        lambda: read_emudeck_paths(config_dir=tmp_path / "cfg", default_emulation_dir=tmp_path / "Emulation"),
    )

    cfg = SimpleNamespace(get=lambda k, d=None: str(cfg_file) if k == "stores.romm.config_file" else d)
    strategy = RommCloudSaveStrategy(str(tmp_path / "local_saves"), config=cfg)
    assert strategy._resolve_store_save_dir("88") == str(saves_dir)

    strategy._api.get_saves = AsyncMock(return_value=[  # type: ignore[method-assign]
        {
            "id": 5,
            "file_name": "EarthBound.srm",
            "download_path": "/api/saves/5/content/EarthBound.srm",
            "updated_at": "2027-01-02T10:00:00Z",
            "missing_from_fs": False,
        },
    ])

    async def _fake_dl(_url: str, dest: Path, **_kwargs: Any) -> Path:
        dest.write_bytes(b"REMOTE_SRAM")
        return dest

    strategy._api.download_to_file = AsyncMock(side_effect=_fake_dl)  # type: ignore[method-assign]
    strategy._api.upload_save = AsyncMock(return_value={"id": 5})  # type: ignore[method-assign]

    assert await strategy._do_sync_down("88", str(saves_dir), force=False) is True
    assert (saves_dir / "EarthBound.srm").read_bytes() == b"REMOTE_SRAM"

    assert await strategy._do_sync_up("88", str(saves_dir)) is True
    strategy._api.upload_save.assert_awaited_once()
    assert strategy._api.upload_save.await_args.kwargs["emulator"] == "retroarch"


def test_romm_iroh_per_rom_glob_isolation_and_cloud_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unifideck.services.cloud_save.iroh_save_paths import resolve_iroh_save_target
    from unifideck.services.cloud_save.iroh_strategy import _matching_glob_files
    from unifideck.services.cloud_save.support import resolve_cloud_support

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    markers_dir = tmp_path / "xdg" / "unifideck" / "romm_installed"
    markers_dir.mkdir(parents=True)
    (markers_dir / "91.json").write_text(json.dumps({
        "rom_id": "91",
        "exe_path": str(tmp_path / "Emulation/roms/snes/Super Mario World [U].sfc"),
        "platform_slug": "snes",
        "platform_fs_slug": "snes",
        "is_emulated": True,
    }), encoding="utf-8")
    (markers_dir / "92.json").write_text(json.dumps({
        "rom_id": "92",
        "exe_path": str(tmp_path / "PCGames/MyWinGame/game.exe"),
        "platform_slug": "win",
        "platform_fs_slug": "win",
        "is_emulated": False,
    }), encoding="utf-8")

    monkeypatch.setattr(
        "unifideck.services.cloud_save.romm_strategy.read_emudeck_paths",
        lambda: read_emudeck_paths(config_dir=tmp_path / "cfg", default_emulation_dir=tmp_path / "Emulation"),
    )

    strategy = RommCloudSaveStrategy(str(tmp_path / "local_saves"))
    target = resolve_iroh_save_target(
        "romm",
        "91",
        local_save_root=str(tmp_path / "local_saves"),
        native_strategy=strategy,
    )
    assert target is not None
    assert target.include_globs == (
        "Super Mario World [[]U[]].*",
        "Super Mario World [[]U[]]_*",
    )

    saves_dir = Path(target.save_dir)
    (saves_dir / "Super Mario World [U].srm").write_bytes(b"SMW_SAVE")
    (saves_dir / "Super Mario World [U]_1.rtc").write_bytes(b"SMW_RTC")
    (saves_dir / "Chrono Trigger.srm").write_bytes(b"OTHER_GAME")

    matched = [p.name for p in _matching_glob_files(saves_dir, target.include_globs)]
    assert matched == ["Super Mario World [U].srm", "Super Mario World [U]_1.rtc"]

    assert resolve_cloud_support("romm", "91", None) is True
    assert resolve_cloud_support("romm", "92", None) is None


@pytest.mark.asyncio
async def test_emudeck_backend_status_and_update_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    # Create a local bare upstream repo simulating dragoonDorise/EmuDeck.
    upstream = tmp_path / "upstream.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(upstream)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(upstream), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Test"], check=True)
    (work / "functions").mkdir()
    (work / "functions" / "all.sh").write_text("# v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "v1"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "HEAD"], check=True, capture_output=True)

    monkeypatch.setattr(
        "unifideck.launcher.emulation.emudeck.EMUDECK_REPO_URL",
        str(upstream),
    )

    cfg_dir = tmp_path / "EmuDeck"
    emu_dir = tmp_path / "Emulation"
    mgr = EmuDeckManager(config_dir=cfg_dir, default_emulation_dir=emu_dir)

    # Before installation: not installed, remote check sees update available.
    st0 = await mgr.get_backend_status(check_remote=True)
    assert st0["installed"] is False
    assert st0["update_available"] is True
    assert len(st0["remote_commit"]) == 7

    # First update clones headless backend and writes settings.sh.
    res1 = await mgr.update_backend()
    assert res1["success"] is True
    assert res1["updated"] is True
    assert (cfg_dir / "backend" / "functions" / "all.sh").read_text(encoding="utf-8") == "# v1\n"
    custom_marker = "# user custom setting\n"
    (cfg_dir / "settings.sh").write_text(
        (cfg_dir / "settings.sh").read_text(encoding="utf-8") + custom_marker,
        encoding="utf-8",
    )

    st1 = await mgr.get_backend_status(check_remote=True)
    assert st1["installed"] is True
    assert st1["update_available"] is False

    # Push a new commit upstream; status detects update_available=True.
    (work / "functions" / "all.sh").write_text("# v2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "v2"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "HEAD"], check=True, capture_output=True)

    st2 = await mgr.get_backend_status(check_remote=True)
    assert st2["update_available"] is True
    assert st2["remote_commit"] != st2["current_commit"]

    # Pretend PCSX2QT launcher is installed; verify refresh_emulators runs it and preserves settings.sh.
    launcher = emu_dir / "tools" / "launchers" / "pcsx2-qt.sh"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)

    refreshed_scripts: list[str] = []

    async def _fake_emudeck_script(bash_body: str, *, paths: Any) -> tuple[int, str]:
        del paths
        refreshed_scripts.append(bash_body)
        return 0, "ok"

    monkeypatch.setattr(mgr, "_run_emudeck_script", _fake_emudeck_script)

    res2 = await mgr.update_backend(refresh_emulators=True)
    assert res2["success"] is True
    assert res2["updated"] is True
    assert res2["previous_commit"] != res2["current_commit"]
    assert res2["refreshed_emulators"] == ["PCSX2QT"]
    assert res2["emulator_errors"] == {}
    assert any("PCSX2QT_install && PCSX2QT_init" in s for s in refreshed_scripts)
    assert (cfg_dir / "backend" / "functions" / "all.sh").read_text(encoding="utf-8") == "# v2\n"
    assert custom_marker in (cfg_dir / "settings.sh").read_text(encoding="utf-8")
