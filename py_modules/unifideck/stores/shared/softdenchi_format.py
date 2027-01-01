"""Binary format helpers for SoftDenchi ``SdW`` executable wrappers.

This module locates the wrapper overlay after a PE32 executable's raw
sections, decrypts its Rnd521-obfuscated configuration, and describes the
optional patches that the wrapper applied.  It has no file-system side
effects; :mod:`unifideck.stores.shared.softdenchi` rebuilds the executable.
"""
from __future__ import annotations

import itertools
import struct
from dataclasses import dataclass

_PE32_MAGIC = 0x10B
_SECTION_HEADER_SIZE = 40


class SoftDenchiError(RuntimeError):
    """A detected SoftDenchi wrapper could not be rebuilt safely."""

    def __init__(self, message: str, *, wrapper_version: str = "") -> None:
        super().__init__(message)
        self.wrapper_version = wrapper_version


@dataclass(frozen=True)
class _Section:
    virtual_address: int
    virtual_size: int
    raw_pointer: int
    raw_size: int


@dataclass(frozen=True)
class _PeInfo:
    overlay_offset: int
    sections: tuple[_Section, ...]


@dataclass(frozen=True)
class _Patch:
    file_name: str
    offset: int
    orig_init: bytes
    length: int
    patched_init: bytes

    @property
    def read_length(self) -> int:
        return 4 if self.length == 0 else self.length


@dataclass(frozen=True)
class _WrapperConfig:
    version: str
    flags: int
    launch_exe: str
    patches: tuple[_Patch, ...]


def _u16(data: bytes | bytearray, offset: int) -> int:
    return int(struct.unpack_from("<H", data, offset)[0])


def _u32(data: bytes | bytearray, offset: int) -> int:
    return int(struct.unpack_from("<I", data, offset)[0])


def _i32(data: bytes | bytearray, offset: int) -> int:
    return int(struct.unpack_from("<i", data, offset)[0])


def _pe_info(data: bytes) -> _PeInfo | None:
    """Return PE layout and the end of the raw sections, or None if not PE32."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    pe_offset = _u32(data, 0x3C)
    if pe_offset + 24 > len(data) or data[pe_offset:pe_offset + 4] != b"PE\0\0":
        return None
    section_count = _u16(data, pe_offset + 6)
    optional_size = _u16(data, pe_offset + 20)
    optional_offset = pe_offset + 24
    if section_count == 0 or optional_size < 2 or optional_offset + optional_size > len(data):
        return None
    if _u16(data, optional_offset) != _PE32_MAGIC:
        return None
    table_offset = optional_offset + optional_size
    table_end = table_offset + section_count * _SECTION_HEADER_SIZE
    if table_end > len(data):
        return None
    sections: list[_Section] = []
    overlay_offset = 0
    for index in range(section_count):
        entry = table_offset + index * _SECTION_HEADER_SIZE
        virtual_size = _u32(data, entry + 8)
        virtual_address = _u32(data, entry + 12)
        raw_size = _u32(data, entry + 16)
        raw_pointer = _u32(data, entry + 20)
        raw_end = raw_pointer + raw_size
        if raw_end > len(data):
            return None
        sections.append(_Section(virtual_address, virtual_size, raw_pointer, raw_size))
        overlay_offset = max(overlay_offset, raw_end)
    if overlay_offset == 0:
        return None
    return _PeInfo(overlay_offset, tuple(sections))


def _rva_to_offset(pe: _PeInfo, rva: int) -> int:
    """Convert an RVA using the section table, matching DenchiUnwrap."""
    sections = sorted(pe.sections, key=lambda section: section.virtual_address)
    for current, following in itertools.pairwise(sections):
        if current.virtual_address <= rva < following.virtual_address:
            return current.raw_pointer + (rva - current.virtual_address)
    last = sections[-1]
    return last.raw_pointer + (rva - last.virtual_address)


class _Rnd521:
    """The reference Rnd521 generator used to encrypt wrapper config/payload."""

    def __init__(self, seed: int) -> None:
        self._x = [0] * 521
        value = 0
        for index in range(17):
            for _ in range(32):
                seed = (seed * 1566083941 + 1) & 0xFFFFFFFF
                value = (value >> 1) | (seed & 0x80000000)
            self._x[index] = value
        self._x[16] = ((self._x[16] << 23) & 0xFFFFFFFF) ^ (self._x[0] >> 9) ^ self._x[15]
        for index in range(17, 521):
            self._x[index] = (
                ((self._x[index - 17] << 23) & 0xFFFFFFFF)
                ^ (self._x[index - 16] >> 9)
                ^ self._x[index - 1]
            )
        for _ in range(3):
            self._shuffle()
        self._index = 520

    def _shuffle(self) -> None:
        for index in range(32):
            self._x[index] ^= self._x[index + 489]
        for index in range(32, 521):
            self._x[index] ^= self._x[index - 32]

    def next_byte(self) -> int:
        self._index += 1
        if self._index >= 521:
            self._shuffle()
            self._index = 0
        return self._x[self._index] & 0xFF


def _xor_region(data: bytearray, offset: int, length: int, key: int) -> None:
    rng = _Rnd521(key)
    for index in range(offset, offset + length):
        data[index] ^= rng.next_byte()


def _decode_name(raw: bytes | bytearray) -> str:
    return bytes(raw).split(b"\0", 1)[0].decode("utf-8", "replace")


def _parse_patch_record(
    config: bytes,
    pos: int,
    *,
    name_size: int,
    version: str,
) -> _Patch:
    file_name = _decode_name(config[pos:pos + name_size])
    offset = _u32(config, pos + name_size)
    orig_init = config[pos + name_size + 4:pos + name_size + 8]
    length = _i32(config, pos + name_size + 8)
    patched_init = config[pos + name_size + 12:pos + name_size + 16]
    if length < 0 or 0 < length < 4:
        raise SoftDenchiError("Invalid SoftDenchi patch length", wrapper_version=version)
    return _Patch(file_name, offset, orig_init, length, patched_init)


def _parse_v4_patches(config: bytes, version: str) -> tuple[_Patch, ...]:
    patches: list[_Patch] = []
    pos = 0x50
    for _ in range(256):
        patch = _parse_patch_record(config, pos, name_size=0x80, version=version)
        if not patch.file_name and patch.offset == 0:
            break
        patches.append(patch)
        pos += 0x94
    return tuple(patches)


def _parse_v2_patches(config: bytes, version: str) -> tuple[_Patch, ...]:
    patches: list[_Patch] = []
    pos = 0x50
    for _ in range(16):
        patch = _parse_patch_record(config, pos, name_size=0x100, version=version)
        if not patch.file_name and patch.offset == 0:
            break
        patches.append(patch)
        pos += 0x114
    return tuple(patches)


def _parse_v1_patches(config: bytes, version: str) -> tuple[_Patch, ...]:
    patches: list[_Patch] = []
    pos = 0x50
    for _ in range(16):
        offset = _u32(config, pos)
        orig_init = config[pos + 4:pos + 8]
        patched_init = config[pos + 8:pos + 12]
        if offset == 0 and orig_init == b"\0" * 4 and patched_init == b"\0" * 4:
            break
        patches.append(_Patch("", offset, orig_init, 0, patched_init))
        pos += 0x10
    return tuple(patches)


def _read_config_plain(
    data: bytes,
    overlay: int,
    config_size: int,
    plain_length: int,
    version: str,
) -> bytearray:
    plain = bytearray(data[overlay:overlay + config_size])
    if len(plain) != config_size:
        raise SoftDenchiError("Truncated SoftDenchi config", wrapper_version=version)
    _xor_region(plain, 0x10, plain_length, _u32(plain, 8))
    return plain


def _decode_v4(data: bytes, overlay: int, version: str) -> _WrapperConfig:
    plain = _read_config_plain(data, overlay, 0xA1B4, 0x9540, version)
    return _WrapperConfig(
        version,
        _i32(plain, 0x4C),
        _decode_name(plain[0x9450:0x9550]),
        _parse_v4_patches(bytes(plain), version),
    )


def _decode_v2(data: bytes, overlay: int, version: str) -> _WrapperConfig:
    plain = _read_config_plain(data, overlay, 0x1290, 0x1280, version)
    return _WrapperConfig(
        version, _i32(plain, 0x4C), "", _parse_v2_patches(bytes(plain), version),
    )


def _decode_v1(data: bytes, overlay: int) -> _WrapperConfig:
    plain = _read_config_plain(data, overlay, 0x150, 0x140, "SdW1")
    return _WrapperConfig(
        "SdW1", _i32(plain, 0x4C), "", _parse_v1_patches(bytes(plain), "SdW1"),
    )


def _decode_config(data: bytes, overlay: int, magic: bytes) -> _WrapperConfig:
    """Decrypt and parse the wrapper header at *overlay*."""
    try:
        if magic in (b"SdW4", b"SdW5", b"SdW6", b"SdW7"):
            return _decode_v4(data, overlay, magic.decode("ascii"))
        if magic in (b"SdW2", b"SdW3"):
            return _decode_v2(data, overlay, magic.decode("ascii"))
        if magic == b"SdW\0":
            return _decode_v1(data, overlay)
        raise SoftDenchiError("Unsupported SoftDenchi wrapper version")
    except (IndexError, struct.error) as exc:
        raise SoftDenchiError("Truncated SoftDenchi config") from exc


def _detect_wrapper(data: bytes) -> tuple[_WrapperConfig, int] | None:
    pe = _pe_info(data)
    if pe is None:
        return None
    overlay = pe.overlay_offset
    if overlay + 4 > len(data):
        return None
    magic = data[overlay:overlay + 4]
    if not (
        magic == b"SdW\0"
        or magic in (b"SdW2", b"SdW3", b"SdW4", b"SdW5", b"SdW6", b"SdW7")
    ):
        return None
    return _decode_config(data, overlay, magic), overlay
