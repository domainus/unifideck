"""GameVault archive handling — compatibility facade over ``stores/shared/archive_extract``."""

from __future__ import annotations

from pathlib import Path

from unifideck.stores.shared import archive_extract as _shared
from unifideck.stores.shared.archive_extract import (
    _EXTRACTORS,
    _STDLIB_ZIP_METHODS,
    _extract_zip,
    _extract_zip_interruptible,
    _zip_needs_tool,
    available_extractors,
    detect_format,
    mkdir_p,
    zip_install_size,
)

_extract_with_tool = _shared._extract_with_tool


async def extract_archive(archive: Path, dest: Path) -> None:
    """Unpack *archive* into *dest*, dispatching through the shared ladder."""
    await _shared.extract_archive(
        archive, dest, extract_with_tool=_extract_with_tool,
    )


__all__ = [
    "_EXTRACTORS",
    "_STDLIB_ZIP_METHODS",
    "_extract_with_tool",
    "_extract_zip",
    "_extract_zip_interruptible",
    "_zip_needs_tool",
    "available_extractors",
    "detect_format",
    "extract_archive",
    "mkdir_p",
    "zip_install_size",
]
