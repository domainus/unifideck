"""Validate DLsite and JAST downloads, including files reused from staging."""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from .launch_target import find_executable, is_macho_header


class DownloadLoginError(RuntimeError):
    """The store sent a sign-in page instead of an archive."""


def local_zip_size(path: Path) -> int:
    """Only accept a regular, readable ZIP, even after restoring a queued import."""
    from .archive_extract import zip_install_size

    if path.is_absolute() and path.suffix.lower() == ".zip" and path.is_file():
        size = zip_install_size(path)
        if size:
            return size
    raise ValueError("Select a valid ZIP archive.")


def check_downloads(store: str, game_id: str, files: list[Path]) -> None:
    # A signed URL can redirect to a login page or notice with HTTP 200.
    # The extractor intentionally accepts standalone files, so check first.
    if not files or len(set(files)) != len(files):
        raise RuntimeError(f"{store} download incomplete: missing or duplicate parts.")
    for path in files:
        with path.open("rb") as stream:
            header = stream.read(8192).removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        if path.name == "restricted-access-notice" or header.startswith(b"<"):
            _check_notice(store, game_id, path, header)
        if not header:
            raise RuntimeError(f"{store} download incomplete: empty part.")
        if len(files) == 1 and header.startswith(b"pk") and not zipfile.is_zipfile(path):
            raise RuntimeError(f"{store} download incomplete: invalid ZIP archive.")


def _check_notice(store: str, game_id: str, path: Path, header: bytes) -> None:
    if path.name == "restricted-access-notice" or b"restricted access to our services from certain regions" in header:
        raise RuntimeError(f"{store} restricted access to {game_id} from this region.")
    if any(word in header for word in (b"login", b"sign in", b"password", b"expiredtoken")):
        raise DownloadLoginError(f"{store} login expired. Please sign in again.")
    if re.search(rb"<(?:!doctype\s+html|html|head|body|error)\b", header):
        raise RuntimeError(f"{store} returned a web page instead of {game_id}. Check access.")


def usable_target(root: Path, candidate: str | None) -> bool:
    """Never trust a filename alone or repair a shortcut outside this game."""
    if not candidate:
        return False
    path = Path(candidate)
    try:
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            return False
        with path.open("rb") as stream:
            header = stream.read(4)
    except (OSError, RuntimeError):
        return False
    if path.suffix.lower() == ".exe":
        return header.startswith(b"MZ")
    return header.startswith((b"#!", b"\x7fELF")) or is_macho_header(header)


def require_launch_target(root: Path, *, prefer_native: bool, title: str) -> str:
    candidate = find_executable(str(root), prefer_native=prefer_native, title=title)
    if not candidate or not usable_target(root, candidate):
        raise RuntimeError("No usable launch target found in the downloaded files.")
    return candidate
