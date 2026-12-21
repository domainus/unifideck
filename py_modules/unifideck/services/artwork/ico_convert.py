"""Zero-dependency pure-Python Windows ICO → PNG converter.

Steam's Linux/macOS CEF client cannot render ``.ico`` files from
``config/grid/<appid>_icon.ico`` or ``shortcuts.vdf``; it requires PNG
(or JPEG). SteamGridDB serves many icons as ``.ico`` containers holding
either an embedded PNG or a DIB/BMP bitmap (32/24/8/4/1-bit) plus a
1-bit transparency AND mask.

This module extracts the highest-resolution entry and returns valid
RGBA PNG bytes using only the Python standard library (``struct`` and
``zlib``), so Unifideck never depends on Pillow at runtime.
"""
from __future__ import annotations

import contextlib
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ICO_MAGIC = b"\x00\x00\x01\x00"
MAX_ICON_DIMENSION = 256


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _encode_rgba_png(width: int, height: int, rows: list[bytes]) -> bytes:
    raw = b"".join(b"\x00" + row for row in rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=6))
        + _png_chunk(b"IEND", b"")
    )


def _parse_ico_entries(data: bytes) -> list[tuple[int, int, int, bytes]]:
    """Return ``[(area, bpp, idx, payload), ...]`` sorted best-first."""
    if len(data) < 6 or data[:4] != ICO_MAGIC:
        return []
    count = struct.unpack_from("<H", data, 4)[0]
    entries: list[tuple[int, int, int, bytes]] = []
    for idx in range(count):
        base = 6 + idx * 16
        if base + 16 > len(data):
            break
        w, h, _colors, _res, _planes, bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", data, base,
        )
        if offset + size > len(data) or size < 8:
            continue
        width = w or 256
        height = h or 256
        entries.append((width * height, bpp, idx, data[offset : offset + size]))
    entries.sort(key=lambda e: (e[0], e[1], -e[2]), reverse=True)
    return entries


def _mask_opaque(mask: bytes, row_idx: int, x: int, mask_stride: int) -> int:
    off = row_idx * mask_stride + (x >> 3)
    if off >= len(mask):
        return 255
    return 0 if (mask[off] & (0x80 >> (x & 7))) else 255


def _decode_row_32(
    xor: bytes, mask: bytes, row_idx: int, width: int,
    xor_stride: int, mask_stride: int, has_alpha: bool,
) -> bytes:
    out = bytearray(width * 4)
    base = row_idx * xor_stride
    for x in range(width):
        b, g, r, a = xor[base + x * 4 : base + x * 4 + 4]
        out[x * 4 : x * 4 + 4] = bytes(
            (r, g, b, a if has_alpha else _mask_opaque(mask, row_idx, x, mask_stride)),
        )
    return bytes(out)


def _decode_row_24(
    xor: bytes, mask: bytes, row_idx: int, width: int,
    xor_stride: int, mask_stride: int,
) -> bytes:
    out = bytearray(width * 4)
    base = row_idx * xor_stride
    for x in range(width):
        b, g, r = xor[base + x * 3 : base + x * 3 + 3]
        out[x * 4 : x * 4 + 4] = bytes(
            (r, g, b, _mask_opaque(mask, row_idx, x, mask_stride)),
        )
    return bytes(out)


def _decode_row_indexed(
    xor: bytes, mask: bytes, palette: list[tuple[int, int, int]],
    row_idx: int, width: int, bpp: int, xor_stride: int, mask_stride: int,
) -> bytes:
    out = bytearray(width * 4)
    base = row_idx * xor_stride
    per_byte = 8 // bpp
    bit_mask = (1 << bpp) - 1
    for x in range(width):
        byte_val = xor[base + (x // per_byte)]
        shift = (per_byte - 1 - (x % per_byte)) * bpp
        color_idx = (byte_val >> shift) & bit_mask
        r, g, b = palette[color_idx] if color_idx < len(palette) else (0, 0, 0)
        out[x * 4 : x * 4 + 4] = bytes(
            (r, g, b, _mask_opaque(mask, row_idx, x, mask_stride)),
        )
    return bytes(out)


def _has_nonzero_alpha(xor: bytes, width: int, height: int, stride: int) -> bool:
    for y in range(height):
        base = y * stride
        for x in range(width):
            if xor[base + x * 4 + 3]:
                return True
    return False


def _read_palette(
    payload: bytes, hdr_size: int, bpp: int, clr_used: int,
) -> tuple[list[tuple[int, int, int]], int] | None:
    pal_count = (clr_used or (1 << bpp)) if bpp <= 8 else 0
    pal_end = hdr_size + pal_count * 4
    if pal_end > len(payload):
        return None
    palette = [
        (payload[hdr_size + i * 4 + 2], payload[hdr_size + i * 4 + 1], payload[hdr_size + i * 4])
        for i in range(pal_count)
    ]
    return palette, pal_end


def _decode_dib_rows(
    xor: bytes, mask: bytes, palette: list[tuple[int, int, int]],
    width: int, height: int, bpp: int, top_down: bool,
) -> list[bytes]:
    xor_stride = ((width * bpp + 31) // 32) * 4
    mask_stride = ((width + 31) // 32) * 4
    has_alpha = bpp == 32 and _has_nonzero_alpha(xor, width, height, xor_stride)
    row_order = range(height) if top_down else range(height - 1, -1, -1)
    if bpp == 32:
        return [_decode_row_32(xor, mask, y, width, xor_stride, mask_stride, has_alpha) for y in row_order]
    if bpp == 24:
        return [_decode_row_24(xor, mask, y, width, xor_stride, mask_stride) for y in row_order]
    return [
        _decode_row_indexed(xor, mask, palette, y, width, bpp, xor_stride, mask_stride)
        for y in row_order
    ]


def _decode_dib_to_png(payload: bytes) -> bytes | None:
    """Decode an uncompressed BITMAPINFOHEADER ICO image into RGBA PNG bytes."""
    if len(payload) < 40:
        return None
    hdr_size, width, raw_h, _planes, bpp, comp = struct.unpack_from("<IiiHHI", payload, 0)
    clr_used = struct.unpack_from("<I", payload, 32)[0]
    height = abs(raw_h) // 2
    if (
        hdr_size < 40 or comp != 0 or bpp not in (1, 4, 8, 24, 32)
        or width <= 0 or height <= 0 or width > 1024 or height > 1024
    ):
        return None
    pal_info = _read_palette(payload, hdr_size, bpp, clr_used)
    if pal_info is None:
        return None
    palette, pal_end = pal_info
    xor_stride = ((width * bpp + 31) // 32) * 4
    xor_end = pal_end + xor_stride * height
    if xor_end > len(payload):
        return None
    rows = _decode_dib_rows(
        payload[pal_end:xor_end], payload[xor_end:], palette,
        width, height, bpp, raw_h < 0,
    )
    return _encode_rgba_png(width, height, rows)


def is_webp(data: bytes) -> bool:
    """Return True when ``data`` starts with a RIFF WEBP header."""
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _png_dimensions_and_ctype(data: bytes) -> tuple[int, int, int] | None:
    """Return ``(width, height, color_type)`` from a PNG IHDR chunk, or None."""
    if len(data) < 26 or not data.startswith(PNG_SIGNATURE):
        return None
    w, h = struct.unpack_from(">II", data, 16)
    return w, h, data[25]


def _run_png_converter(src_path: str, dst_path: str, *, max_dim: int) -> bool:
    """Best-effort convert/resize any image to ≤ ``max_dim`` 8-bit RGBA PNG."""
    magick = shutil.which("magick") or shutil.which("convert")
    if magick:
        cmd = [
            magick, src_path,
            "-resize", f"{max_dim}x{max_dim}>",
            "-alpha", "on", "-depth", "8",
            f"PNG32:{dst_path}",
        ]
        if subprocess.run(cmd, check=False, capture_output=True, timeout=15).returncode == 0:
            return True
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        vf = f"scale='min({max_dim},iw)':'min({max_dim},ih)':force_original_aspect_ratio=decrease,format=rgba"
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", src_path, "-vf", vf, "-frames:v", "1", dst_path]
        if subprocess.run(cmd, check=False, capture_output=True, timeout=15).returncode == 0:
            return True
    dwebp = shutil.which("dwebp")
    if dwebp:
        cmd = [dwebp, "-quiet", src_path, "-o", dst_path]
        if subprocess.run(cmd, check=False, capture_output=True, timeout=15).returncode == 0:
            return True
    return False


def _transcode_icon_to_png(data: bytes, ext_hint: str, *, max_dim: int = MAX_ICON_DIMENSION) -> bytes | None:
    """Transcode ``data`` via host CLI tools into a compact RGBA PNG."""
    try:
        with tempfile.TemporaryDirectory(prefix="unifideck-icon-") as tmp:
            src = Path(tmp) / f"in.{ext_hint}"
            dst = Path(tmp) / "out.png"
            src.write_bytes(data)
            if not _run_png_converter(str(src), str(dst), max_dim=max_dim):
                return None
            out = dst.read_bytes()
            return out if out.startswith(PNG_SIGNATURE) else None
    except Exception:
        return None


def needs_icon_normalization(data: bytes) -> bool:
    """True when an icon file is ICO, WebP, JPEG (3-channel), or oversized/non-RGBA PNG."""
    if data.startswith((ICO_MAGIC, b"\xff\xd8\xff")) or is_webp(data):
        return True
    info = _png_dimensions_and_ctype(data)
    if info is not None:
        w, h, ctype = info
        return w > MAX_ICON_DIMENSION or h > MAX_ICON_DIMENSION or ctype != 6
    return False


def _run_square_icon_crop(src_path: str, dst_path: str, *, size: int = MAX_ICON_DIMENSION) -> bool:
    """Center-crop a cover image into a ``size x size`` 8-bit RGBA PNG icon."""
    magick = shutil.which("magick") or shutil.which("convert")
    if magick:
        cmd = [
            magick, src_path,
            "-resize", f"{size}x{size}^",
            "-gravity", "center",
            "-extent", f"{size}x{size}",
            "-alpha", "on", "-depth", "8",
            f"PNG32:{dst_path}",
        ]
        if subprocess.run(cmd, check=False, capture_output=True, timeout=15).returncode == 0:
            return True
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        vf = (
            f"crop=min(iw\\,ih):min(iw\\,ih),"
            f"scale={size}:{size},format=rgba"
        )
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", src_path, "-vf", vf, "-frames:v", "1", dst_path]
        if subprocess.run(cmd, check=False, capture_output=True, timeout=15).returncode == 0:
            return True
    return False


def derive_icon_from_cover(grid_dir: str, unsigned_app_id: int) -> bytes | None:
    """Derive a 256×256 RGBA PNG icon from an existing cover in ``grid_dir``.

    Last-resort fallback used only when SteamGridDB, store APIs, and store
    fallbacks produced no icon, so games with cover art never show a blank
    gray square in Steam's sidebar.
    """
    base = Path(grid_dir)
    if not base.is_dir():
        return None
    for suffix in (".png", ".jpg", "p.png", "p.jpg"):
        src = base / f"{unsigned_app_id}{suffix}"
        if not src.is_file():
            continue
        with contextlib.suppress(Exception), tempfile.TemporaryDirectory(prefix="unifideck-crop-") as tmp:
            dst = Path(tmp) / "icon.png"
            if _run_square_icon_crop(str(src), str(dst)):
                out = dst.read_bytes()
                if out.startswith(PNG_SIGNATURE):
                    return out
    return None


def _normalize_png_icon(data: bytes) -> bytes:
    """Downscale/RGBA-normalize a PNG icon when oversized or non-RGBA."""
    info = _png_dimensions_and_ctype(data)
    if info is None:
        return data
    w, h, ctype = info
    if w <= MAX_ICON_DIMENSION and h <= MAX_ICON_DIMENSION and ctype == 6:
        return data
    transcoded = _transcode_icon_to_png(data, "png")
    return transcoded if transcoded is not None else data


def normalize_icon_bytes(data: bytes) -> bytes | None:
    """Ensure shortcut icons are compact ≤256×256 8-bit RGBA PNGs when tools exist.

    Steam's Linux ``CShortcut::GetIconImage`` requires 8-bit 4-channel RGBA and
    Steam's IPC base64-encodes shortcut icons in memory. Converts ``.ico`` and
    WebP payloads to PNG, and downscales oversized PNGs (>256px) when a system
    converter (``magick`` / ``ffmpeg`` / ``dwebp``) is available.
    """
    if data.startswith(ICO_MAGIC):
        converted = ico_to_png(data)
        if converted is None:
            return None
        data = converted
    if is_webp(data):
        return _transcode_icon_to_png(data, "webp")
    if data.startswith(PNG_SIGNATURE):
        return _normalize_png_icon(data)
    if data.startswith(b"\xff\xd8\xff"):
        transcoded = _transcode_icon_to_png(data, "jpg")
        return transcoded if transcoded is not None else data
    return None


def ico_to_png(data: bytes) -> bytes | None:
    """Convert raw ``.ico`` bytes into PNG bytes, or return ``None`` on invalid input."""
    if data.startswith(PNG_SIGNATURE):
        return data
    for _area, _bpp, _idx, payload in _parse_ico_entries(data):
        if payload.startswith(PNG_SIGNATURE):
            return payload
        converted = _decode_dib_to_png(payload)
        if converted is not None:
            return converted
    return None
