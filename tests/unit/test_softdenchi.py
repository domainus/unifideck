"""Install-time removal of SoftDenchi's executable wrapper."""
from __future__ import annotations

import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.services.download import windows_deps
from unifideck.stores.dlsite.api import DlsiteApiClient
from unifideck.stores.dlsite.install import DlsiteInstaller
from unifideck.stores.dmm.dgp_api import DmmDgpApiClient
from unifideck.stores.dmm.dgp_install import DgpInstallOutcome
from unifideck.stores.dmm.install import DmmInstaller
from unifideck.stores.dmm.session import DmmSessionStore
from unifideck.stores.dmm.web_api import DmmWebApiClient
from unifideck.stores.jastusa.api import JastUsaApiClient
from unifideck.stores.jastusa.auth import JastUsaAuth
from unifideck.stores.jastusa.install import JastUsaInstaller
from unifideck.stores.shared.softdenchi import (
    SoftDenchiError,
    remove_softdenchi_for_launch,
    unwrap_softdenchi,
)
from unifideck.stores.shared.softdenchi_format import _Rnd521

_SD7_FLAGS = 0x60A


def _minimal_pe(text: bytes = b"\x90" * 0x200) -> bytes:
    raw_pointer = 0x400
    raw_size = max(0x200, ((len(text) + 0x1FF) // 0x200) * 0x200)
    image = bytearray(raw_pointer + raw_size)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 0x80)
    image[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", image, 0x84, 0x14C, 1)
    struct.pack_into("<H", image, 0x94, 0xE0)
    optional = 0x98
    struct.pack_into("<H", image, optional, 0x10B)
    struct.pack_into("<I", image, optional + 16, 0x1000)
    struct.pack_into("<I", image, optional + 20, 0x1000)
    struct.pack_into("<I", image, optional + 28, 0x400000)
    struct.pack_into("<I", image, optional + 32, 0x1000)
    struct.pack_into("<I", image, optional + 36, 0x200)
    struct.pack_into("<I", image, optional + 56, 0x2000)
    struct.pack_into("<I", image, optional + 60, 0x400)
    section = optional + 0xE0
    image[section:section + 8] = b".text\0\0\0"
    struct.pack_into("<IIII", image, section + 8, len(text), 0x1000, raw_size, raw_pointer)
    image[raw_pointer:raw_pointer + len(text)] = text
    return bytes(image)


def _xor(data: bytes, seed: int) -> bytes:
    rng = _Rnd521(seed)
    return bytes(value ^ rng.next_byte() for value in data)


@dataclass(frozen=True)
class _PatchSpec:
    file_name: str
    offset: int
    orig_init: bytes
    patched_init: bytes
    length: int
    wrapped: bytes


def _patch_spec(
    file_name: str,
    offset: int,
    original: bytes,
    patched_init: bytes,
) -> _PatchSpec:
    assert len(original) >= 4 and len(patched_init) == 4
    wrapped = patched_init + _xor(original[4:], offset)
    return _PatchSpec(file_name, offset, original[:4], patched_init, len(original), wrapped)


def _config(
    version: str,
    flags: int,
    launch_exe: str,
    patches: tuple[_PatchSpec, ...],
) -> bytes:
    if version in {"SdW4", "SdW5", "SdW6", "SdW7"}:
        config = bytearray(0xA1B4)
        name_size, stride, count, plain_length = 0x80, 0x94, 256, 0x9540
        config[0x9450:0x9550] = launch_exe.encode()[:255].ljust(0x100, b"\0")
    elif version in {"SdW2", "SdW3"}:
        config = bytearray(0x1290)
        name_size, stride, count, plain_length = 0x100, 0x114, 16, 0x1280
    elif version == "SdW1":
        config = bytearray(0x150)
        name_size, stride, count, plain_length = 0, 0x10, 16, 0x140
    else:
        raise AssertionError(f"unknown test wrapper version {version}")
    magic = b"SdW\0" if version == "SdW1" else version.encode()
    config[:4] = magic
    key = 0x5EBA3A39
    struct.pack_into("<I", config, 8, key)
    struct.pack_into("<i", config, 0x4C, flags)
    pos = 0x50
    for patch in patches[:count]:
        if version == "SdW1":
            struct.pack_into("<I", config, pos, patch.offset)
            config[pos + 4:pos + 8] = patch.orig_init
            config[pos + 8:pos + 12] = patch.patched_init
        else:
            encoded = patch.file_name.replace("\\", "/").encode()
            config[pos:pos + name_size] = encoded[:name_size - 1].ljust(name_size, b"\0")
            struct.pack_into("<I", config, pos + name_size, patch.offset)
            config[pos + name_size + 4:pos + name_size + 8] = patch.orig_init
            struct.pack_into("<i", config, pos + name_size + 8, patch.length)
            config[pos + name_size + 12:pos + name_size + 16] = patch.patched_init
        pos += stride
    config[0x10:0x10 + plain_length] = _xor(bytes(config[0x10:0x10 + plain_length]), key)
    return bytes(config)


def _wrapper(
    payload: bytes,
    *,
    version: str = "SdW7",
    flags: int = _SD7_FLAGS,
    launch_exe: str = "Game.log",
    patches: tuple[_PatchSpec, ...] = (),
) -> bytes:
    outer = bytearray(_minimal_pe())
    config = _config(version, flags, launch_exe, patches)
    return bytes(outer) + config + b"\0" * (0x10000 - len(config)) + payload


def test_rnd521_matches_known_denchi_unwrap_stream() -> None:
    rng = _Rnd521(0x5EBA3A39)
    assert bytes(rng.next_byte() for _ in range(32)).hex() == (
        "4f63ee1718773d34c952557451b6957d18cbb26572feca64279cbeaff983576c"
    )


def test_unwrap_sd7_replaces_wrapper_keeps_backup_and_is_idempotent(tmp_path: Path) -> None:
    payload = _minimal_pe(b"Clean game payload")
    wrapper = _wrapper(payload)
    exe = tmp_path / "Game.exe"
    exe.write_bytes(wrapper)
    exe.chmod(0o640)

    result = unwrap_softdenchi(exe)

    assert result.removed is True
    assert result.exe_path == str(exe)
    assert result.wrapper_version == "SdW7"
    assert result.original_exe == str(tmp_path / "Game.exe.softdenchi")
    assert exe.read_bytes() == payload
    assert exe.stat().st_mode & 0o777 == 0o640
    assert Path(result.original_exe).read_bytes() == wrapper
    assert windows_deps.suggest(tmp_path, "dmm", exe.name) == ""

    again = unwrap_softdenchi(exe)
    assert again.removed is False
    assert again.wrapper_version == ""
    assert again.marker_fields() == {}
    assert exe.read_bytes() == payload


@pytest.mark.parametrize("version", ["SdW1", "SdW2", "SdW3", "SdW4", "SdW5", "SdW6", "SdW7"])
def test_unwrap_all_reference_wrapper_versions(tmp_path: Path, version: str) -> None:
    payload = _minimal_pe(b"Version " + version.encode())
    exe = tmp_path / "Game.exe"
    exe.write_bytes(_wrapper(payload, version=version))

    result = unwrap_softdenchi(exe)

    assert result.removed is True
    assert result.wrapper_version == version
    assert exe.read_bytes() == payload


def test_unwrap_preserves_the_recorded_symlink_path(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "home"
    link.symlink_to(real, target_is_directory=True)
    payload = _minimal_pe(b"Symlink game")
    exe = link / "Game.exe"
    exe.write_bytes(_wrapper(payload))

    result = unwrap_softdenchi(exe, game_root=link)

    assert result.exe_path == str(exe)
    assert result.original_exe == str(link / "Game.exe.softdenchi")
    assert exe.read_bytes() == payload


def test_unwrap_restores_rva_main_patch_and_aux_file_patch(tmp_path: Path) -> None:
    payload = bytearray(_minimal_pe())
    payload[0x400:0x408] = b"ORIGINAL"
    payload = bytes(payload)
    main = _patch_spec("", 0x1000, b"ORIGINAL", b"WRAP")
    wrapped_payload = bytearray(payload)
    wrapped_payload[0x400:0x408] = main.wrapped

    original_data = b"header--" + b"DATA1234" + b"-tail"
    file_patch = _patch_spec("data.bin", 0x8, b"DATA1234", b"LOCK")
    wrapped_data = bytearray(original_data)
    wrapped_data[0x8:0x8 + file_patch.length] = file_patch.wrapped
    (tmp_path / "data.bin").write_bytes(bytes(wrapped_data))
    exe = tmp_path / "Game.exe"
    exe.write_bytes(_wrapper(bytes(wrapped_payload), patches=(main, file_patch)))

    result = unwrap_softdenchi(exe)

    assert result.removed is True
    assert result.patched_files == ("Game.exe", "data.bin")
    assert exe.read_bytes() == payload
    assert (tmp_path / "data.bin").read_bytes() == original_data
    assert Path(result.original_exe).is_file()


def test_unpatch_on_disk_uses_direct_offsets(tmp_path: Path) -> None:
    payload = bytearray(_minimal_pe())
    payload[0x400:0x408] = b"ORIGINAL"
    payload = bytes(payload)
    patch = _patch_spec("", 0x400, b"ORIGINAL", b"WRAP")
    wrapped_payload = bytearray(payload)
    wrapped_payload[0x400:0x408] = patch.wrapped
    exe = tmp_path / "Game.exe"
    exe.write_bytes(
        _wrapper(bytes(wrapped_payload), flags=_SD7_FLAGS | 0x100, patches=(patch,)),
    )

    result = unwrap_softdenchi(exe)

    assert result.removed is True
    assert exe.read_bytes() == payload
    assert result.patched_files == ("Game.exe",)


def test_on_disk_mode_falls_back_without_modifying_files(tmp_path: Path) -> None:
    payload = _minimal_pe()
    wrapper = _wrapper(payload, flags=_SD7_FLAGS | 0x40)
    exe = tmp_path / "Game.exe"
    exe.write_bytes(wrapper)

    result = remove_softdenchi_for_launch(tmp_path, "Game.exe")

    assert result.removed is False
    assert result.wrapper_version == "SdW7"
    assert "on-disk" in result.reason
    assert result.marker_fields() == {
        "softdenchi_removed": False,
        "softdenchi_wrapper": "SdW7",
    }
    assert exe.read_bytes() == wrapper
    assert not (tmp_path / "Game.exe.softdenchi").exists()


def test_malformed_wrapper_falls_back_without_modifying_files(tmp_path: Path) -> None:
    wrapper = _wrapper(_minimal_pe(b"payload"), flags=_SD7_FLAGS)
    truncated = wrapper[:0x600 + 0x10000 + 0x20]
    exe = tmp_path / "Game.exe"
    exe.write_bytes(truncated)

    result = remove_softdenchi_for_launch(tmp_path, exe)

    assert result.removed is False
    assert result.wrapper_version == "SdW7"
    assert exe.read_bytes() == truncated
    assert not (tmp_path / "Game.exe.softdenchi").exists()


@pytest.mark.parametrize("patch_name", ["../outside.txt", "missing.bin"])
def test_aux_patch_outside_game_or_missing_falls_back(tmp_path: Path, patch_name: str) -> None:
    root = tmp_path / "game"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"header--DATA1234-tail")
    payload = _minimal_pe()
    patch = _patch_spec(patch_name, 0x8, b"DATA1234", b"LOCK")
    wrapper = _wrapper(payload, patches=(patch,))
    exe = root / "Game.exe"
    exe.write_bytes(wrapper)

    result = remove_softdenchi_for_launch(root, exe)

    assert result.removed is False
    assert result.wrapper_version == "SdW7"
    assert exe.read_bytes() == wrapper
    assert outside.read_bytes() == b"header--DATA1234-tail"


def test_malformed_wrapper_raises_for_direct_callers(tmp_path: Path) -> None:
    exe = tmp_path / "Game.exe"
    exe.write_bytes(_wrapper(_minimal_pe())[:0x604])

    with pytest.raises(SoftDenchiError):
        unwrap_softdenchi(exe)


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["dmm", "dlsite", "jastusa"])
async def test_installers_remove_softdenchi_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: str,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    payload = _minimal_pe(b"Playable game")
    wrapper = _wrapper(payload)
    archive = tmp_path / "game.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("TestGame/Game.exe", wrapper)
        zf.writestr("TestGame/data.bin", b"content")
    install_root = tmp_path / "Games"

    if store == "dmm":
        sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
        installer: Any = DmmInstaller(
            web_api=DmmWebApiClient(sessions),
            dgp_api=DmmDgpApiClient(sessions),
            default_install_root=str(install_root),
            download_dir=str(tmp_path / "staging"),
            game_lookup=lambda gid: {"title": "Test Game"},
        )
        game_id = "dlsoft_ahsarch_9999"
    elif store == "dlsite":
        installer = DlsiteInstaller(
            api=MagicMock(spec=DlsiteApiClient),
            default_install_root=str(install_root),
            download_dir=str(tmp_path / "staging"),
            work_lookup=lambda wid: {"title": "Test Game"},
        )
        game_id = "RJ999999"
    else:
        installer = JastUsaInstaller(
            api=MagicMock(spec=JastUsaApiClient),
            auth=MagicMock(spec=JastUsaAuth),
            default_install_root=str(install_root),
            download_dir=str(tmp_path / "staging"),
            game_lookup=lambda gid: {"title": "Test Game"},
            library_refresher=AsyncMock(),
        )
        game_id = "79"

    result = await installer.install_game(
        game_id,
        install_path=str(install_root),
        local_archive=str(archive),
    )

    assert result.success is True, result.error
    exe = Path(result.metadata["exe_path"])
    backup = exe.with_name(exe.name + ".softdenchi")
    assert result.metadata["softdenchi_removed"] is True
    assert result.metadata["softdenchi_wrapper"] == "SdW7"
    assert result.metadata["softdenchi_original_exe"] == str(backup)
    assert exe.read_bytes() == payload  # noqa: ASYNC240
    assert backup.read_bytes() == wrapper
    marker = installer.get_install_info(game_id)
    assert marker is not None
    assert marker["softdenchi_removed"] is True
    assert marker["softdenchi_wrapper"] == "SdW7"
    assert marker["softdenchi_original_exe"] == str(backup)


@pytest.mark.asyncio
async def test_dmm_dgp_install_removes_softdenchi_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    payload = _minimal_pe(b"DGP game")
    wrapper = _wrapper(payload)
    game_dir = tmp_path / "DgpGame"
    game_dir.mkdir()
    (game_dir / "Game.exe").write_bytes(wrapper)
    outcome = DgpInstallOutcome(
        game_dir=game_dir,
        created_dir=game_dir,
        latest_version="1.0.0",
        total_size=len(wrapper),
        exec_file_name="Game.exe",
    )
    monkeypatch.setattr(
        "unifideck.stores.dmm.install.install_dgp_game",
        AsyncMock(return_value=outcome),
    )
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    installer = DmmInstaller(
        web_api=DmmWebApiClient(sessions),
        dgp_api=DmmDgpApiClient(sessions),
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=lambda gid: {"title": "DGP Test"},
    )

    result = await installer.install_game("dgp_GCL_sample")

    assert result.success is True, result.error
    assert (game_dir / "Game.exe").read_bytes() == payload
    assert (game_dir / "Game.exe.softdenchi").read_bytes() == wrapper
    assert result.metadata["softdenchi_removed"] is True
    assert result.metadata["softdenchi_wrapper"] == "SdW7"
