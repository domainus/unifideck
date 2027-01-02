"""Stdlib-only emulation platform specs, headless EmuDeck backend, and launch routing."""

from __future__ import annotations

from .emudeck import EmuDeckManager, EmuDeckPaths, read_emudeck_paths
from .platforms import RommPlatformSpec, resolve_platform_spec
from .routing import EmulationLaunchSpec, resolve_emulation_launch

__all__ = [
    "EmuDeckManager",
    "EmuDeckPaths",
    "EmulationLaunchSpec",
    "RommPlatformSpec",
    "read_emudeck_paths",
    "resolve_emulation_launch",
    "resolve_platform_spec",
]
