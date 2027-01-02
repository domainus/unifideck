"""Automatic BIOS/firmware sync from RomM ``/api/firmware`` into EmuDeck bios dir."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from unifideck.launcher.emulation.platforms import RommPlatformSpec

from .api import RommApiClient, RommApiError, firmware_download_url
from .auth import RommAuth

logger = logging.getLogger(__name__)


def _file_matches_firmware(dest: Path, entry: dict[str, Any]) -> bool:
    if not dest.is_file():
        return False
    expected_size = int(entry.get("file_size_bytes") or 0)
    if expected_size > 0 and dest.stat().st_size != expected_size:
        return False
    expected_md5 = str(entry.get("md5_hash") or "").strip().lower()
    if expected_md5:
        digest = hashlib.md5(dest.read_bytes(), usedforsecurity=False).hexdigest().lower()
        return digest == expected_md5
    return True


def _bios_target_dir(bios_root: Path, spec: RommPlatformSpec) -> Path:
    if spec.bios_subdir:
        return bios_root / spec.bios_subdir
    return bios_root


async def ensure_platform_firmware(
    api: RommApiClient,
    auth: RommAuth,
    *,
    platform_id: int,
    spec: RommPlatformSpec,
    bios_root: Path,
) -> list[Path]:
    """Download any missing firmware/BIOS files for *platform_id* from RomM."""
    if spec.is_pc or platform_id <= 0 or not auth.is_authenticated():
        return []
    try:
        items = await api.get_firmware(
            auth.server_url,
            platform_id,
            auth_headers=auth.auth_headers(),
            verify_ssl=auth.verify_ssl,
        )
    except RommApiError as exc:
        logger.warning("[RommBIOS] Could not query firmware for platform=%d: %s", platform_id, exc)
        return []

    target_dir = _bios_target_dir(bios_root, spec)
    downloaded: list[Path] = []
    for entry in items:
        if entry.get("missing_from_fs"):
            continue
        fw_id = entry.get("id")
        file_name = str(entry.get("file_name") or "").strip()
        if not fw_id or not file_name or "/" in file_name or "\\" in file_name:
            continue
        dest = target_dir / file_name
        if _file_matches_firmware(dest, entry):
            continue
        url = firmware_download_url(auth.server_url, fw_id, file_name)
        try:
            await api.download_to_file(
                url,
                dest,
                auth_headers=auth.auth_headers(),
                verify_ssl=auth.verify_ssl,
            )
            downloaded.append(dest)
            logger.info("[RommBIOS] Downloaded firmware %s -> %s", file_name, dest)
        except Exception as exc:
            logger.warning("[RommBIOS] Failed downloading %s: %s", file_name, exc)
    return downloaded
