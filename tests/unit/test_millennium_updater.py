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
