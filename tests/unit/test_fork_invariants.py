"""Regression guardrails locking in fork-specific invariants across upstream merges."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from unifideck.config import ConfigValidator
from unifideck.services.updater.service import UpdaterService

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_defaults_config_validates_cleanly_including_xbox_pc_source() -> None:
    """Shipped defaults/config.json must pass strict schema validation cleanly."""
    defaults = REPO_ROOT / "defaults" / "config.json"
    raw = json.loads(defaults.read_text(encoding="utf-8"))
    assert raw["stores"]["microsoft"]["xbox_pc"]["source"] == ""

    validator = ConfigValidator(bus=None)
    result = await validator.validate_config(
        defaults_path=str(defaults),
        user_path=None,
    )
    assert result.success, f"defaults/config.json failed schema validation: {result.errors}"
    assert result.errors == []


def test_fork_updater_and_build_script_point_to_domainus_repo() -> None:
    assert "domainus/unifideck" in UpdaterService.GITHUB_API_URL
    build_sh = (REPO_ROOT / "build-plugin.sh").read_text(encoding="utf-8")
    assert 'GH_REPO_SLUG="domainus/unifideck"' in build_sh
    assert '"bin/unifideck-iroh"' in build_sh


def test_manifests_share_identical_version() -> None:
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    plg = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    millennium_pkg = json.loads(
        (REPO_ROOT / "millennium" / "plugin.json").read_text(encoding="utf-8"),
    )
    assert pkg["version"]
    assert plg["version"] == pkg["version"]
    assert millennium_pkg["version"] == pkg["version"]


def test_fork_stores_iroh_and_millennium_entrypoints_exist() -> None:
    for rel in (
        "py_modules/unifideck/stores/dlsite/store.py",
        "py_modules/unifideck/stores/jastusa/store.py",
        "py_modules/unifideck/stores/dmm/store.py",
        "py_modules/unifideck/services/cloud_save/iroh_strategy.py",
        "py_modules/unifideck/services/updater/millennium_installer.py",
        "millennium/daemon.py",
        "millennium/install.sh",
        ".github/workflows/release.yml",
    ):
        assert (REPO_ROOT / rel).is_file(), f"Missing fork file: {rel}"
