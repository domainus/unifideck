"""Self-updater installer for Millennium (Linux/Bazzite & macOS) installs.

Decky Loader installs updates via its native ``utilities/install_plugin``
websocket handler. Millennium runs Unifideck via ``millennium/daemon.py``,
so this module provides the equivalent verified download, Zip-Slip-safe
extraction, atomic file replacement, and delayed daemon restart.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import shutil
import ssl
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

logger = logging.getLogger(__name__)

_ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
    },
)
_USER_AGENT = "Unifideck-Millennium-Updater/1.0"
_CHUNK_BYTES = 131_072
_ELF_MAGIC = b"\x7fELF"
_MACHO_MAGICS: frozenset[bytes] = frozenset(
    {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe"},
)
_DARWIN_IROH_ASSET = "unifideck-iroh-darwin-arm64"
_SHA256SUMS_ASSET = "SHA256SUMS.txt"


def is_millennium_install(app_dir: Path) -> bool:
    """True when *app_dir* looks like a Millennium daemon install."""
    if os.environ.get("UNIFIDECK_MILLENNIUM") == "1":
        return True
    return (app_dir / "millennium" / "daemon.py").is_file()


def default_millennium_plugin_dir() -> Path:
    """Resolve the active Millennium plugin target directory for this OS."""
    override = os.environ.get("MILLENNIUM_PLUGINS_DIR")
    if override:
        return Path(override) / "unifideck"
    if platform.system() == "Darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Millennium"
            / "plugins"
            / "unifideck"
        )
    return Path.home() / ".local" / "share" / "millennium" / "plugins" / "unifideck"


def validate_asset_url(url: str) -> str:
    """Verify *url* is an HTTPS GitHub release URL."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError(f"Unsupported update URL host: {host or '<empty>'}")
    return url.strip()


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    """Extract *zip_path* into *dest_dir* rejecting Zip Slip entries."""
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe zip entry path: {info.filename}")
            target = (dest_root / rel).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise ValueError(f"Zip entry escapes destination: {info.filename}")
        zf.extractall(dest_root)

    candidate = dest_root / "Unifideck"
    return candidate if candidate.is_dir() else dest_root


def _is_elf_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) == _ELF_MAGIC
    except OSError:
        return False


def _is_macho_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) in _MACHO_MAGICS
    except OSError:
        return False


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse ``sha256sum`` output lines into ``{filename: sha256_hex}``."""
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].lower(), parts[1].lstrip("*").strip()
        if len(digest) == 64 and name:
            out[Path(name).name] = digest
    return out


def _sibling_asset_url(asset_url: str, filename: str) -> str:
    base = asset_url.rsplit("/", 1)[0]
    return validate_asset_url(f"{base}/{filename}")


async def _fetch_release_sha256sums(
    asset_url: str,
    ssl_ctx: ssl.SSLContext,
) -> dict[str, str]:
    """Best-effort fetch of sibling ``SHA256SUMS.txt`` from the same release."""
    try:
        sums_url = _sibling_asset_url(asset_url, _SHA256SUMS_ASSET)
    except ValueError:
        return {}
    timeout = aiohttp.ClientTimeout(total=30, sock_read=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                sums_url, headers={"User-Agent": _USER_AGENT}, ssl=ssl_ctx,
            ) as resp:
                if resp.status != 200:
                    return {}
                return parse_sha256sums(await resp.text())
    except Exception as exc:
        logger.debug("[Updater] SHA256SUMS.txt unavailable: %s", exc)
        return {}


async def _update_darwin_iroh_binary(
    asset_url: str,
    app_dir: Path,
    ssl_ctx: ssl.SSLContext,
    sums: dict[str, str],
    tmp_dir: Path,
) -> bool:
    """Download & verify native macOS arm64 ``unifideck-iroh`` when on Apple Silicon."""
    if platform.system() != "Darwin" or platform.machine().lower() not in {"arm64", "aarch64"}:
        return False
    try:
        iroh_url = _sibling_asset_url(asset_url, _DARWIN_IROH_ASSET)
        expected = sums.get(_DARWIN_IROH_ASSET, "")
        dl_path = tmp_dir / _DARWIN_IROH_ASSET
        await _download_release_zip(iroh_url, dl_path, ssl_ctx, expected_sha256=expected)
        if not _is_macho_binary(dl_path):
            raise ValueError("Downloaded macOS unifideck-iroh is not a Mach-O binary")
        _copy_if_present(dl_path, app_dir / "bin" / "unifideck-iroh", executable=True)
        logger.info("[Updater] updated native macOS arm64 unifideck-iroh binary")
        return True
    except Exception as exc:
        logger.warning("[Updater] macOS unifideck-iroh binary update skipped: %s", exc)
        return False


def _should_copy_binary(src: Path, dst: Path) -> bool:
    """Avoid overwriting a native macOS Mach-O binary with a Linux ELF binary."""
    if platform.system() == "Darwin":
        from unifideck.core.binaries.mac_tools import TOOLS
        # Linux zipapps also carry architecture-specific shared libraries.
        if src.name in TOOLS or (_is_elf_binary(src) and dst.is_file()):
            return False
    return True


def _replace_tree(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    tmp = dst.parent / f".{dst.name}.update_tmp"
    backup = dst.parent / f".{dst.name}.update_old"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if dst.exists():
        dst.rename(backup)
    try:
        tmp.rename(dst)
    except Exception:
        if backup.exists() and not dst.exists():
            backup.rename(dst)
        raise
    finally:
        shutil.rmtree(backup, ignore_errors=True)


def _copy_if_present(src: Path, dst: Path, *, executable: bool = False) -> None:
    if not src.is_file():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp"
    shutil.copy2(src, tmp)
    if executable:
        tmp.chmod(tmp.stat().st_mode | 0o111)
    tmp.replace(dst)


def _sync_bins(src_bin: Path, dst_bin: Path) -> None:
    if not src_bin.is_dir():
        return
    dst_bin.mkdir(parents=True, exist_ok=True)
    for item in src_bin.iterdir():
        if not item.is_file():
            continue
        target = dst_bin / item.name
        if not _should_copy_binary(item, target):
            continue
        _copy_if_present(item, target, executable=True)


def apply_extracted_update(
    extracted_root: Path,
    app_dir: Path,
    millennium_plugin_dir: Path | None = None,
) -> dict[str, Any]:
    """Apply an extracted release tree onto *app_dir* and Millennium plugin dir."""
    src_pkg = extracted_root / "py_modules" / "unifideck"
    if not src_pkg.is_dir():
        raise ValueError("Release archive missing py_modules/unifideck")

    _replace_tree(src_pkg, app_dir / "py_modules" / "unifideck")

    # Sync pure-Python vendored ``websockets`` too so in-app self-updates heal
    # earlier installs that shipped a partial vendored copy.
    src_websockets = extracted_root / "py_modules" / "websockets"
    if src_websockets.is_dir():
        _replace_tree(src_websockets, app_dir / "py_modules" / "websockets")

    if (extracted_root / "defaults").is_dir():
        _replace_tree(extracted_root / "defaults", app_dir / "defaults")
    elif (extracted_root / "config.json").is_file():
        _copy_if_present(
            extracted_root / "config.json",
            app_dir / "defaults" / "config.json",
        )

    for fname in ("main.py", "package.json", "plugin.json", "README.md", "LICENSE"):
        _copy_if_present(extracted_root / fname, app_dir / fname)

    _sync_bins(extracted_root / "bin", app_dir / "bin")
    _copy_if_present(
        extracted_root / "millennium" / "daemon.py",
        app_dir / "millennium" / "daemon.py",
        executable=True,
    )

    updated_frontend = False
    millennium_dist = extracted_root / "millennium" / "dist"
    plugin_target = millennium_plugin_dir or default_millennium_plugin_dir()
    if (millennium_dist / ".millennium" / "Dist" / "index.js").is_file():
        plugin_target.parent.mkdir(parents=True, exist_ok=True)
        _replace_tree(millennium_dist, plugin_target)
        updated_frontend = True

    return {
        "updated_backend": True,
        "updated_frontend": updated_frontend,
        "app_dir": str(app_dir),
    }


def schedule_daemon_restart() -> bool:
    """Spawn a detached 1-second delayed restart of the Millennium daemon."""
    system = platform.system()
    if system == "Darwin":
        uid = os.getuid()
        cmd = f"sleep 1 && launchctl kickstart -k gui/{uid}/com.unifideck.daemon"
    elif system == "Linux":
        cmd = "sleep 1 && systemctl --user restart unifideck-daemon.service"
    else:
        return False
    try:
        subprocess.Popen(
            ["/bin/sh", "-c", cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError as exc:
        logger.warning("[Updater] failed to schedule daemon restart: %s", exc)
        return False


async def _download_release_zip(
    url: str,
    dest_zip: Path,
    ssl_ctx: ssl.SSLContext,
    expected_sha256: str = "",
) -> str:
    """Stream *url* to *dest_zip*, verifying optional SHA-256."""
    hasher = hashlib.sha256()
    headers = {"User-Agent": _USER_AGENT}
    timeout = aiohttp.ClientTimeout(total=300, sock_read=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers=headers, ssl=ssl_ctx) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Release download failed with HTTP {resp.status}")
            with dest_zip.open("wb") as fh:
                async for chunk in resp.content.iter_chunked(_CHUNK_BYTES):
                    hasher.update(chunk)
                    fh.write(chunk)
    digest = hasher.hexdigest().lower()
    want = expected_sha256.strip().lower()
    if want and digest != want:
        raise ValueError(f"SHA-256 mismatch: expected {want}, got {digest}")
    return digest


async def _stage_and_apply_release(
    *,
    safe_url: str,
    app_dir: Path,
    ssl_ctx: ssl.SSLContext,
    expected_sha256: str,
    millennium_plugin_dir: Path | None,
) -> tuple[dict[str, Any], str]:
    with tempfile.TemporaryDirectory(prefix="unifideck-update-") as tmp_str:
        tmp_dir = Path(tmp_str)
        sums = await _fetch_release_sha256sums(safe_url, ssl_ctx)
        zip_name = Path(urlparse(safe_url).path).name
        want_sha = expected_sha256.strip() or sums.get(zip_name, "")
        zip_path = tmp_dir / "release.zip"
        digest = await _download_release_zip(
            safe_url, zip_path, ssl_ctx, expected_sha256=want_sha,
        )
        extracted = await asyncio.to_thread(
            _safe_extract_zip, zip_path, tmp_dir / "extract",
        )
        result = await asyncio.to_thread(
            apply_extracted_update, extracted, app_dir, millennium_plugin_dir,
        )
        result["updated_darwin_iroh"] = await _update_darwin_iroh_binary(
            safe_url, app_dir, ssl_ctx, sums, tmp_dir,
        )
        return result, digest


async def install_millennium_release(
    *,
    asset_url: str,
    app_dir: Path,
    ssl_ctx: ssl.SSLContext,
    expected_sha256: str = "",
    millennium_plugin_dir: Path | None = None,
    restart: bool = True,
) -> dict[str, Any]:
    """Download, verify, extract, and install a release ZIP for Millennium."""
    safe_url = validate_asset_url(asset_url)
    if not is_millennium_install(app_dir):
        raise RuntimeError(
            "Self-install RPC is only available for Millennium daemon installs",
        )

    result, digest = await _stage_and_apply_release(
        safe_url=safe_url,
        app_dir=app_dir,
        ssl_ctx=ssl_ctx,
        expected_sha256=expected_sha256,
        millennium_plugin_dir=millennium_plugin_dir,
    )
    restarted = schedule_daemon_restart() if restart else False
    result["sha256"] = digest
    result["restart_scheduled"] = restarted
    logger.info(
        "[Updater] installed Millennium update (frontend=%s, restart=%s)",
        result["updated_frontend"],
        restarted,
    )
    return result
