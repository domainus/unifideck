"""Unit tests for Millennium in-app self-updater."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from unifideck.services.updater.millennium_installer import (
    _safe_extract_zip,
    _should_copy_binary,
    apply_extracted_update,
    is_millennium_install,
    validate_asset_url,
)


def test_validate_asset_url_enforces_https_github_allowlist() -> None:
    ok = "https://github.com/domainus/unifideck/releases/download/Release-0.9.3/unifideck.prod.v0.9.3.zip"
    assert validate_asset_url(ok) == ok

    for bad in (
        "http://github.com/domainus/unifideck/releases/download/x.zip",
        "https://evil.example.com/unifideck.zip",
        "file:///etc/passwd",
        "",
    ):
        with pytest.raises(ValueError, match="Unsupported update URL"):
            validate_asset_url(bad)


def test_safe_extract_zip_rejects_zip_slip(tmp_path: Path) -> None:
    bad_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(ValueError, match="Unsafe zip entry"):
        _safe_extract_zip(bad_zip, tmp_path / "out")


def test_apply_extracted_update_replaces_backend_and_millennium_frontend(
    tmp_path: Path,
) -> None:
    extracted = tmp_path / "extracted" / "Unifideck"
    (extracted / "py_modules" / "unifideck").mkdir(parents=True)
    (extracted / "py_modules" / "unifideck" / "marker.py").write_text("V = '0.9.3'\n")
    (extracted / "py_modules" / "websockets").mkdir(parents=True)
    (extracted / "py_modules" / "websockets" / "proxy.py").write_text("# proxy\n")
    (extracted / "millennium" / "dist" / ".millennium" / "Dist").mkdir(parents=True)
    (extracted / "millennium" / "dist" / ".millennium" / "Dist" / "index.js").write_text(
        "console.log('0.9.3');\n",
    )
    (extracted / "millennium" / "daemon.py").write_text("#!/usr/bin/env python3\n")
    (extracted / "package.json").write_text('{"version": "0.9.3"}\n')
    (extracted / "config.json").write_text('{"schema_version": 1}\n')

    app_dir = tmp_path / "app"
    (app_dir / "py_modules" / "unifideck").mkdir(parents=True)
    (app_dir / "py_modules" / "unifideck" / "old.py").write_text("OLD = 1\n")
    (app_dir / "millennium").mkdir(parents=True)
    (app_dir / "millennium" / "daemon.py").write_text("# old\n")
    plugin_target = tmp_path / "millennium_plugins" / "unifideck"

    assert is_millennium_install(app_dir)

    res = apply_extracted_update(extracted, app_dir, millennium_plugin_dir=plugin_target)
    assert res["updated_backend"] is True
    assert res["updated_frontend"] is True
    assert (app_dir / "py_modules" / "unifideck" / "marker.py").is_file()
    assert not (app_dir / "py_modules" / "unifideck" / "old.py").exists()
    assert (app_dir / "py_modules" / "websockets" / "proxy.py").is_file()
    assert (app_dir / "defaults" / "config.json").is_file()
    assert (plugin_target / ".millennium" / "Dist" / "index.js").is_file()


def test_darwin_preserves_native_macho_over_linux_elf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    src_elf = tmp_path / "src_iroh"
    dst_macho = tmp_path / "dst_iroh"
    src_elf.write_bytes(b"\x7fELF\x02\x01\x01\x00")
    dst_macho.write_bytes(b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01")
    assert _should_copy_binary(src_elf, dst_macho) is False


def test_parse_sha256sums_parses_standard_and_binary_lines() -> None:
    from unifideck.services.updater.millennium_installer import parse_sha256sums

    h1 = "a" * 64
    h2 = "B" * 64
    text = f"""
    # Release checksums
    {h1}  dist/unifideck.prod.v0.9.3.zip
    {h2} *unifideck-iroh-darwin-arm64
    invalid-line
    short  ignored.bin
    """
    assert parse_sha256sums(text) == {
        "unifideck.prod.v0.9.3.zip": h1,
        "unifideck-iroh-darwin-arm64": "b" * 64,
    }


@pytest.mark.asyncio
async def test_update_darwin_iroh_binary_validates_macho_and_checksum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import hashlib
    import ssl

    from unifideck.services.updater import millennium_installer as mi

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")

    macho_bytes = b"\xcf\xfa\xed\xfe" + b"\x00" * 64
    macho_sha = hashlib.sha256(macho_bytes).hexdigest()
    asset_url = "https://github.com/domainus/unifideck/releases/download/Release-0.9.3/unifideck.prod.v0.9.3.zip"
    app_dir = tmp_path / "app"
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()

    async def _fake_download(_url: str, dest: Path, _ssl: ssl.SSLContext, expected_sha256: str = "") -> str:
        await asyncio.to_thread(dest.write_bytes, macho_bytes)
        actual = hashlib.sha256(macho_bytes).hexdigest()
        if expected_sha256 and actual != expected_sha256:
            raise ValueError("checksum mismatch")
        return actual

    monkeypatch.setattr(mi, "_download_release_zip", _fake_download)

    ok = await mi._update_darwin_iroh_binary(
        asset_url, app_dir, ssl.create_default_context(),
        {"unifideck-iroh-darwin-arm64": macho_sha}, tmp_dir,
    )
    assert ok is True
    assert (app_dir / "bin" / "unifideck-iroh").read_bytes() == macho_bytes

    # Non-Mach-O payload must be rejected and not overwrite the existing binary
    async def _fake_elf(_url: str, dest: Path, _ssl: ssl.SSLContext, expected_sha256: str = "") -> str:
        await asyncio.to_thread(dest.write_bytes, b"\x7fELF" + b"\x00" * 64)
        return ""

    monkeypatch.setattr(mi, "_download_release_zip", _fake_elf)
    rejected = await mi._update_darwin_iroh_binary(
        asset_url, app_dir, ssl.create_default_context(), {}, tmp_dir,
    )
    assert rejected is False
    assert (app_dir / "bin" / "unifideck-iroh").read_bytes() == macho_bytes


@pytest.mark.asyncio
async def test_start_async_services_skips_linux_only_services_on_darwin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from unifideck.services.bootstrap import startup

    monkeypatch.setattr(startup, "_self_heal_executable_bits", lambda: None)

    def _make_container() -> SimpleNamespace:
        return SimpleNamespace(
            memory_sampler=None,
            download=None,
            cloudsave=SimpleNamespace(start=AsyncMock()),
            account=None,
            playtime=None,
            playtime_sync=None,
            achievements=None,
            security=None,
            launch_history=None,
            proton=SimpleNamespace(start=AsyncMock()),
            edge_browser=SimpleNamespace(start=AsyncMock()),
            shortcut=None,
        )

    monkeypatch.setattr(startup.sys, "platform", "darwin")
    c_mac = _make_container()
    await startup.start_async_services(c_mac)  # type: ignore[arg-type]
    c_mac.cloudsave.start.assert_awaited_once()
    c_mac.proton.start.assert_not_awaited()
    c_mac.edge_browser.start.assert_not_awaited()

    monkeypatch.setattr(startup.sys, "platform", "linux")
    c_lin = _make_container()
    await startup.start_async_services(c_lin)  # type: ignore[arg-type]
    c_lin.cloudsave.start.assert_awaited_once()
    c_lin.proton.start.assert_awaited_once()
    c_lin.edge_browser.start.assert_awaited_once()
