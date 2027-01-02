"""RomM platform slug -> EmuDeck emulator, launcher, BIOS, and save mapping."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RommPlatformSpec:
    """How a RomM platform maps to EmuDeck's pre-configured emulator runtime."""

    emulator_id: str
    emudeck_prefix: str
    launcher_script: str
    rom_subdir: str
    save_subdir: str
    bios_subdir: str = ""
    retroarch_core: str = ""
    keep_archive: bool = False
    is_pc: bool = False
    rom_extensions: tuple[str, ...] = ()
    extra_launch_args: tuple[str, ...] = ()


_PC_SPEC = RommPlatformSpec(
    emulator_id="pc",
    emudeck_prefix="",
    launcher_script="",
    rom_subdir="pc",
    save_subdir="",
    is_pc=True,
)

_RA_NES = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="nes", save_subdir="retroarch/saves", retroarch_core="mesen_libretro.so",
    keep_archive=True, rom_extensions=(".nes", ".fds", ".unf", ".zip", ".7z"),
)
_RA_SNES = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="snes", save_subdir="retroarch/saves", retroarch_core="bsnes_libretro.so",
    keep_archive=True, rom_extensions=(".sfc", ".smc", ".bs", ".zip", ".7z"),
)
_RA_GB = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="gb", save_subdir="retroarch/saves", retroarch_core="gambatte_libretro.so",
    keep_archive=True, rom_extensions=(".gb", ".zip", ".7z"),
)
_RA_GBC = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="gbc", save_subdir="retroarch/saves", retroarch_core="gambatte_libretro.so",
    keep_archive=True, rom_extensions=(".gbc", ".gb", ".zip", ".7z"),
)
_RA_GBA = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="gba", save_subdir="retroarch/saves", retroarch_core="mgba_libretro.so",
    keep_archive=True, rom_extensions=(".gba", ".zip", ".7z"),
)
_RA_N64 = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="n64", save_subdir="retroarch/saves", retroarch_core="mupen64plus_next_libretro.so",
    keep_archive=True, rom_extensions=(".z64", ".n64", ".v64", ".zip", ".7z"),
)
_RA_SMS = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="mastersystem", save_subdir="retroarch/saves", retroarch_core="genesis_plus_gx_libretro.so",
    keep_archive=True, rom_extensions=(".sms", ".zip", ".7z"),
)
_RA_GENESIS = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="genesis", save_subdir="retroarch/saves", retroarch_core="genesis_plus_gx_libretro.so",
    keep_archive=True, rom_extensions=(".md", ".gen", ".smd", ".bin", ".zip", ".7z"),
)
_RA_GG = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="gamegear", save_subdir="retroarch/saves", retroarch_core="genesis_plus_gx_libretro.so",
    keep_archive=True, rom_extensions=(".gg", ".zip", ".7z"),
)
_RA_SEGACD = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="segacd", save_subdir="retroarch/saves", retroarch_core="genesis_plus_gx_libretro.so",
    keep_archive=False, rom_extensions=(".m3u", ".chd", ".cue", ".iso"),
)
_RA_32X = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="sega32x", save_subdir="retroarch/saves", retroarch_core="picodrive_libretro.so",
    keep_archive=True, rom_extensions=(".32x", ".zip", ".7z"),
)
_RA_SATURN = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="saturn", save_subdir="retroarch/saves", retroarch_core="mednafen_saturn_libretro.so",
    keep_archive=False, rom_extensions=(".m3u", ".chd", ".cue", ".iso"),
)
_RA_PCE = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="pcengine", save_subdir="retroarch/saves", retroarch_core="mednafen_pce_libretro.so",
    keep_archive=True, rom_extensions=(".pce", ".chd", ".cue", ".zip", ".7z"),
)
_RA_NEOGEO = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="neogeo", save_subdir="retroarch/saves", retroarch_core="fbneo_libretro.so",
    keep_archive=True, rom_extensions=(".zip", ".7z"),
)
_RA_ARCADE = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="arcade", save_subdir="retroarch/saves", retroarch_core="fbneo_libretro.so",
    bios_subdir="mame/bios", keep_archive=True, rom_extensions=(".zip", ".7z"),
)
_RA_DOS = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="dos", save_subdir="retroarch/saves", retroarch_core="dosbox_pure_libretro.so",
    keep_archive=True, rom_extensions=(".zip", ".dosz", ".exe", ".com", ".bat"),
)
_RA_ATARI2600 = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="atari2600", save_subdir="retroarch/saves", retroarch_core="stella_libretro.so",
    keep_archive=True, rom_extensions=(".a26", ".bin", ".zip", ".7z"),
)
_RA_ATARI7800 = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="atari7800", save_subdir="retroarch/saves", retroarch_core="prosystem_libretro.so",
    keep_archive=True, rom_extensions=(".a78", ".bin", ".zip", ".7z"),
)
_RA_LYNX = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="atarilynx", save_subdir="retroarch/saves", retroarch_core="mednafen_lynx_libretro.so",
    keep_archive=True, rom_extensions=(".lnx", ".zip", ".7z"),
)
_RA_WONDERSWAN = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="wonderswancolor", save_subdir="retroarch/saves", retroarch_core="mednafen_wswan_libretro.so",
    keep_archive=True, rom_extensions=(".wsc", ".ws", ".zip", ".7z"),
)
_RA_NGP = RommPlatformSpec(
    emulator_id="retroarch", emudeck_prefix="RetroArch", launcher_script="retroarch.sh",
    rom_subdir="ngpc", save_subdir="retroarch/saves", retroarch_core="mednafen_ngp_libretro.so",
    keep_archive=True, rom_extensions=(".ngc", ".ngp", ".zip", ".7z"),
)

_DOLPHIN_GC = RommPlatformSpec(
    emulator_id="dolphin", emudeck_prefix="Dolphin", launcher_script="dolphin-emu.sh",
    rom_subdir="gc", save_subdir="dolphin/GC", keep_archive=False,
    rom_extensions=(".rvz", ".iso", ".gcz", ".ciso", ".gcm", ".m3u"),
    extra_launch_args=("-b", "-e"),
)
_DOLPHIN_WII = RommPlatformSpec(
    emulator_id="dolphin", emudeck_prefix="Dolphin", launcher_script="dolphin-emu.sh",
    rom_subdir="wii", save_subdir="dolphin/Wii", keep_archive=False,
    rom_extensions=(".rvz", ".wbfs", ".iso", ".gcz", ".ciso"),
    extra_launch_args=("-b", "-e"),
)
_DUCKSTATION_PS1 = RommPlatformSpec(
    emulator_id="duckstation", emudeck_prefix="DuckStation", launcher_script="duckstation.sh",
    rom_subdir="psx", save_subdir="duckstation/saves", keep_archive=False,
    rom_extensions=(".m3u", ".chd", ".cue", ".pbp", ".iso", ".bin"),
    extra_launch_args=("-batch", "-fullscreen"),
)
_PCSX2_PS2 = RommPlatformSpec(
    emulator_id="pcsx2", emudeck_prefix="PCSX2QT", launcher_script="pcsx2-qt.sh",
    rom_subdir="ps2", save_subdir="pcsx2/saves", keep_archive=False,
    rom_extensions=(".chd", ".iso", ".cso", ".gz", ".bin"),
    extra_launch_args=("-batch", "-fullscreen"),
)
_RPCS3_PS3 = RommPlatformSpec(
    emulator_id="rpcs3", emudeck_prefix="RPCS3", launcher_script="rpcs3.sh",
    rom_subdir="ps3", save_subdir="rpcs3/saves", keep_archive=False,
    rom_extensions=(".bin", ".iso", ".ps3"),
    extra_launch_args=("--no-gui",),
)
_SHADPS4_PS4 = RommPlatformSpec(
    emulator_id="shadps4", emudeck_prefix="ShadPS4", launcher_script="shadps4.sh",
    rom_subdir="ps4", save_subdir="shadps4/saves", keep_archive=False,
    rom_extensions=(".bin", ".pkg"),
)
_PPSSPP_PSP = RommPlatformSpec(
    emulator_id="ppsspp", emudeck_prefix="PPSSPP", launcher_script="ppsspp.sh",
    rom_subdir="psp", save_subdir="ppsspp/saves", keep_archive=False,
    rom_extensions=(".chd", ".cso", ".iso", ".pbp"),
    extra_launch_args=("--fullscreen",),
)
_VITA3K_VITA = RommPlatformSpec(
    emulator_id="vita3k", emudeck_prefix="Vita3K", launcher_script="vita3k.sh",
    rom_subdir="psvita", save_subdir="vita3k/saves", keep_archive=False,
    rom_extensions=(".vpk", ".zip", ".psvita"),
)
_MELONDS_NDS = RommPlatformSpec(
    emulator_id="melonds", emudeck_prefix="MelonDS", launcher_script="melonds.sh",
    rom_subdir="nds", save_subdir="melonds/saves", keep_archive=False,
    rom_extensions=(".nds", ".dsi"),
    extra_launch_args=("-f",),
)
_AZAHAR_3DS = RommPlatformSpec(
    emulator_id="azahar", emudeck_prefix="Azahar", launcher_script="azahar.sh",
    rom_subdir="n3ds", save_subdir="azahar/saves", keep_archive=False,
    rom_extensions=(".cci", ".3ds", ".cxi", ".cia", ".app"),
    extra_launch_args=("-f",),
)
_CEMU_WIIU = RommPlatformSpec(
    emulator_id="cemu", emudeck_prefix="Cemu", launcher_script="cemu-native.sh",
    rom_subdir="wiiu", save_subdir="cemu/saves", keep_archive=False,
    rom_extensions=(".wua", ".wux", ".wud", ".rpx"),
    extra_launch_args=("-f", "-g"),
)
_RYUJINX_SWITCH = RommPlatformSpec(
    emulator_id="ryujinx", emudeck_prefix="Ryujinx", launcher_script="ryujinx.sh",
    rom_subdir="switch", save_subdir="ryujinx/saves", bios_subdir="ryujinx/keys",
    keep_archive=False, rom_extensions=(".nsp", ".xci", ".nca", ".nro"),
    extra_launch_args=("--fullscreen",),
)
_FLYCAST_DC = RommPlatformSpec(
    emulator_id="flycast", emudeck_prefix="Flycast", launcher_script="flycast.sh",
    rom_subdir="dreamcast", save_subdir="flycast/saves", bios_subdir="dc",
    keep_archive=False, rom_extensions=(".chd", ".gdi", ".cdi", ".cue", ".m3u"),
)
_XEMU_XBOX = RommPlatformSpec(
    emulator_id="xemu", emudeck_prefix="Xemu", launcher_script="xemu-emu.sh",
    rom_subdir="xbox", save_subdir="xemu/saves", keep_archive=False,
    rom_extensions=(".xiso", ".iso"),
    extra_launch_args=("-full-screen", "-dvd_path"),
)
_XENIA_X360 = RommPlatformSpec(
    emulator_id="xenia", emudeck_prefix="Xenia", launcher_script="xenia.sh",
    rom_subdir="xbox360", save_subdir="xenia/saves", keep_archive=False,
    rom_extensions=(".iso", ".xex", ".zar"),
    extra_launch_args=("--fullscreen=true",),
)
_SCUMMVM = RommPlatformSpec(
    emulator_id="scummvm", emudeck_prefix="ScummVM", launcher_script="scummvm.sh",
    rom_subdir="scummvm", save_subdir="scummvm/saves", keep_archive=False,
    rom_extensions=(".scummvm",),
)

_PLATFORM_MAP: dict[str, RommPlatformSpec] = {
    # Nintendo
    "nes": _RA_NES, "famicom": _RA_NES, "fds": _RA_NES, "fc": _RA_NES,
    "snes": _RA_SNES, "sfam": _RA_SNES, "sfc": _RA_SNES, "super-nintendo": _RA_SNES,
    "gb": _RA_GB, "gameboy": _RA_GB,
    "gbc": _RA_GBC, "gameboy-color": _RA_GBC,
    "gba": _RA_GBA, "gameboy-advance": _RA_GBA,
    "n64": _RA_N64, "nintendo-64": _RA_N64,
    "nds": _MELONDS_NDS, "ds": _MELONDS_NDS, "nintendo-ds": _MELONDS_NDS, "dsi": _MELONDS_NDS,
    "3ds": _AZAHAR_3DS, "n3ds": _AZAHAR_3DS, "nintendo-3ds": _AZAHAR_3DS,
    "ngc": _DOLPHIN_GC, "gc": _DOLPHIN_GC, "gamecube": _DOLPHIN_GC,
    "wii": _DOLPHIN_WII,
    "wiiu": _CEMU_WIIU, "wii-u": _CEMU_WIIU,
    "switch": _RYUJINX_SWITCH, "nintendo-switch": _RYUJINX_SWITCH,
    # Sony
    "psx": _DUCKSTATION_PS1, "ps1": _DUCKSTATION_PS1, "ps": _DUCKSTATION_PS1, "playstation": _DUCKSTATION_PS1,
    "ps2": _PCSX2_PS2, "playstation-2": _PCSX2_PS2,
    "ps3": _RPCS3_PS3, "playstation-3": _RPCS3_PS3,
    "ps4": _SHADPS4_PS4, "playstation-4": _SHADPS4_PS4,
    "psp": _PPSSPP_PSP, "playstation-portable": _PPSSPP_PSP,
    "psvita": _VITA3K_VITA, "vita": _VITA3K_VITA, "playstation-vita": _VITA3K_VITA,
    # Sega
    "sms": _RA_SMS, "mastersystem": _RA_SMS, "master-system": _RA_SMS,
    "genesis": _RA_GENESIS, "genesis-slash-megadrive": _RA_GENESIS, "megadrive": _RA_GENESIS, "md": _RA_GENESIS,
    "gamegear": _RA_GG, "gg": _RA_GG, "game-gear": _RA_GG,
    "segacd": _RA_SEGACD, "sega-cd": _RA_SEGACD, "megacd": _RA_SEGACD,
    "sega32": _RA_32X, "sega32x": _RA_32X, "32x": _RA_32X,
    "saturn": _RA_SATURN, "sega-saturn": _RA_SATURN,
    "dc": _FLYCAST_DC, "dreamcast": _FLYCAST_DC, "naomi": _FLYCAST_DC, "atomiswave": _FLYCAST_DC,
    # Microsoft
    "xbox": _XEMU_XBOX,
    "xbox360": _XENIA_X360, "xbox-360": _XENIA_X360,
    # Atari / NEC / SNK / Bandai / Arcade / ScummVM
    "atari2600": _RA_ATARI2600, "atari-2600": _RA_ATARI2600,
    "atari7800": _RA_ATARI7800, "atari-7800": _RA_ATARI7800,
    "lynx": _RA_LYNX, "atarilynx": _RA_LYNX,
    "tg16": _RA_PCE, "pce": _RA_PCE, "pcengine": _RA_PCE, "turbografx16": _RA_PCE, "turbografx-16": _RA_PCE,
    "neogeo": _RA_NEOGEO, "neo-geo": _RA_NEOGEO, "neogeoaes": _RA_NEOGEO, "neogeomvs": _RA_NEOGEO,
    "ngp": _RA_NGP, "ngpc": _RA_NGP,
    "wonderswan": _RA_WONDERSWAN, "ws": _RA_WONDERSWAN, "wonderswan-color": _RA_WONDERSWAN, "wsc": _RA_WONDERSWAN,
    "arcade": _RA_ARCADE, "mame": _RA_ARCADE, "fbneo": _RA_ARCADE, "cps1": _RA_ARCADE, "cps2": _RA_ARCADE, "cps3": _RA_ARCADE,
    "scummvm": _SCUMMVM,
    # PC & DOS
    "dos": _RA_DOS, "msdos": _RA_DOS,
    "win": _PC_SPEC, "windows": _PC_SPEC, "win3x": _PC_SPEC, "pc": _PC_SPEC, "linux": _PC_SPEC,
}


def unique_emulator_specs() -> list[RommPlatformSpec]:
    """Return one representative platform spec per managed EmuDeck emulator."""
    seen: set[str] = set()
    out: list[RommPlatformSpec] = []
    for spec in _PLATFORM_MAP.values():
        if spec.is_pc or not spec.emudeck_prefix or not spec.launcher_script:
            continue
        if spec.emulator_id in seen:
            continue
        seen.add(spec.emulator_id)
        out.append(spec)
    return out


def resolve_platform_spec(
    platform_slug: str,
    platform_fs_slug: str = "",
) -> RommPlatformSpec | None:
    """Resolve a RomM platform slug/fs_slug to its EmuDeck/PC execution spec."""
    for raw in (platform_slug, platform_fs_slug):
        key = (raw or "").strip().lower().replace("_", "-")
        if key in _PLATFORM_MAP:
            return _PLATFORM_MAP[key]
        compact = key.replace("-", "")
        if compact in _PLATFORM_MAP:
            return _PLATFORM_MAP[compact]
    return None
