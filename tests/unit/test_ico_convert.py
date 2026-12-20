"""Unit tests for pure-Python ICO → PNG icon conversion and shortcut icon healing."""
from __future__ import annotations

import struct

from unifideck.services.artwork.ico_convert import (
    PNG_SIGNATURE,
    _encode_rgba_png,
    ico_to_png,
)
from unifideck.services.shortcut.events import _apply_icon_updates, _heal_grid_ico_files
from unifideck.services.shortcut.reconcile_helpers import local_icon_path


def _wrap_ico(payload: bytes, width: int, height: int, bpp: int) -> bytes:
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack(
        "<BBBBHHII",
        width % 256,
        height % 256,
        0,
        0,
        1,
        bpp,
        len(payload),
        22,
    )
    return header + entry + payload


def _make_32bit_dib(width: int, height: int, bgra: bytes) -> bytes:
    dib = struct.pack(
        "<IiiHHIIiiII",
        40, width, height * 2, 1, 32, 0, len(bgra), 0, 0, 0, 0,
    )
    mask_stride = ((width + 31) // 32) * 4
    return dib + bgra + (b"\x00" * (mask_stride * height))


def test_ico_to_png_extracts_embedded_png() -> None:
    png = _encode_rgba_png(2, 2, [b"\xff\x00\x00\xff" * 2, b"\x00\xff\x00\xff" * 2])
    ico = _wrap_ico(png, 2, 2, 32)
    out = ico_to_png(ico)
    assert out == png


def test_ico_to_png_converts_32bit_bmp_dib() -> None:
    dib = _make_32bit_dib(2, 2, b"\x11\x22\x33\xff" * 4)
    ico = _wrap_ico(dib, 2, 2, 32)
    out = ico_to_png(ico)
    assert out is not None
    assert out.startswith(PNG_SIGNATURE)


def test_local_icon_path_rejects_urls_and_ico() -> None:
    assert local_icon_path("https://miyuki.jast.moe/a.png") == ""
    assert local_icon_path("http://example.com/a.jpg") == ""
    assert local_icon_path("/tmp/3000000001_icon.ico") == ""
    assert local_icon_path("/tmp/3000000001_icon.png") == "/tmp/3000000001_icon.png"


def test_heal_grid_ico_files_and_apply_icon_updates(tmp_path) -> None:
    appid = -1234567890
    unsigned = (appid & 0xFFFFFFFF) | 0x80000000
    dib = _make_32bit_dib(2, 2, b"\x10\x20\x30\xff" * 4)
    ico_file = tmp_path / f"{unsigned}_icon.ico"
    ico_file.write_bytes(_wrap_ico(dib, 2, 2, 32))

    healed = _heal_grid_ico_files(str(tmp_path))
    assert healed == 1
    assert not ico_file.exists()
    png_file = tmp_path / f"{unsigned}_icon.png"
    assert png_file.exists()
    assert png_file.read_bytes().startswith(PNG_SIGNATURE)

    shortcuts = {
        "0": {
            "appid": appid,
            "Exe": '"/bin/unifideck-launcher"',
            "LaunchOptions": "gog:1",
            "icon": "https://miyuki.jast.moe/broken.png",
        },
        "1": {
            "appid": -1234567891,
            "Exe": '"/bin/unifideck-launcher"',
            "LaunchOptions": "gog:2",
            "icon": "https://miyuki.jast.moe/no-local.png",
        },
    }
    updated = _apply_icon_updates(shortcuts, str(tmp_path), "/bin/unifideck-launcher")
    assert updated == 2
    assert shortcuts["0"]["icon"] == str(png_file)
    assert shortcuts["1"]["icon"] == ""
