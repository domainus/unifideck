"""Shift-left tests for host-compatible CLI binary resolution.

Bundled store CLIs (``nile``, ``legendary``, ``gogdl``, ``comet``,
``maxima-cli``) are Linux x86_64 ELF binaries for SteamOS. On macOS
(Millennium Desktop), executing them fails with ``ENOEXEC`` on every
UpdateSweep unless the resolver filters incompatible OS binary formats
and falls through cleanly to PATH/Homebrew or ``None``.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from unifideck.core.types.domain import CLITool
from unifideck.launcher.ea import maxima

br = importlib.import_module("unifideck.core.binaries.binary_resolver")


def _make_exec(path: Path, header: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + b"\x00" * 16)
    path.chmod(0o755)
    return path


def test_macos_skips_bundled_linux_elf_and_falls_through_to_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled = _make_exec(tmp_path / "bundled" / "nile", b"\x7fELF")
    native = _make_exec(tmp_path / "brew" / "nile", b"\xcf\xfa\xed\xfe")

    monkeypatch.setattr(br.sys, "platform", "darwin")
    monkeypatch.setattr(br.shutil, "which", lambda _name: str(native))

    resolver = br.BinaryResolver()
    resolved = resolver.resolve(CLITool("nile", [str(bundled)]))
    assert resolved == str(native)


def test_macos_returns_none_when_only_linux_elf_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled = _make_exec(tmp_path / "bundled" / "nile", b"\x7fELF")

    monkeypatch.setattr(br.sys, "platform", "darwin")
    monkeypatch.setattr(br.shutil, "which", lambda _name: None)
    monkeypatch.setattr(br.Path, "home", classmethod(lambda _cls: tmp_path / "home"))

    resolver = br.BinaryResolver()
    assert resolver.resolve(CLITool("nile", [str(bundled)])) is None


def test_linux_accepts_elf_and_skips_macho(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    macho = _make_exec(tmp_path / "mac" / "nile", b"\xcf\xfa\xed\xfe")
    elf = _make_exec(tmp_path / "linux" / "nile", b"\x7fELF")

    monkeypatch.setattr(br.sys, "platform", "linux")
    monkeypatch.setattr(br.shutil, "which", lambda _name: None)

    resolver = br.BinaryResolver()
    assert resolver.resolve(CLITool("nile", [str(macho), str(elf)])) == str(elf)


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_shebang_scripts_accepted_on_all_unix_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str,
) -> None:
    script = _make_exec(tmp_path / "bin" / "winetricks", b"#!/bin/sh\n")
    monkeypatch.setattr(br.sys, "platform", platform)

    resolver = br.BinaryResolver()
    assert resolver.resolve(CLITool("winetricks", [str(script)])) == str(script)


def test_maxima_find_cli_skips_linux_elf_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_exec(tmp_path / "bin" / "maxima-cli", b"\x7fELF")

    monkeypatch.setattr(maxima.sys, "platform", "darwin")
    assert maxima.find_cli(tmp_path) is None

    monkeypatch.setattr(maxima.sys, "platform", "linux")
    assert maxima.find_cli(tmp_path) == tmp_path / "bin" / "maxima-cli"
