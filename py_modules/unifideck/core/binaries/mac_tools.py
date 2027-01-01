"""Pinned macOS release assets for Millennium's store tools."""
from __future__ import annotations

import hashlib
import platform
import sys
import tempfile
import urllib.request
from pathlib import Path

# Release path, Apple Silicon SHA-256, Intel SHA-256.
TOOLS = {
    "nile": (
        "imLinguin/nile/releases/download/v1.1.2/nile_macOS_{arch}",
        "a07b64bc48d4754b25acb22895f47ab9e54960ee25efa5ffbfc6e23a5259a377",
        "37951bc7f993666a29b5c03135eb0a7f3ce335546eb2e3e59e0e2261d182a263",
    ),
    "comet": (
        "imLinguin/comet/releases/download/v0.4.1/comet-{rust}-apple-darwin",
        "febd8a153282f997ecb6c372fa7cb1ea094481227655ab6b60b22c4af331cb6d",
        "0fd562bfa2d92652b80c8b3361fe40f55a9bc6aee5ba49ba21e7eb0e58e6578e",
    ),
    "gogdl": (
        "Heroic-Games-Launcher/heroic-gogdl/releases/download/v1.3.0/gogdl_macos_{arch}",
        "a85ae9ef80a3e7840b19a416dd4b3c5db2054508c6147315f1c22faa63a29b38",
        "a3d1e20f09371eb9032a4837eb576b585456728a6f2f420e6877e5cccd4c434d",
    ),
    "legendary": (
        "Heroic-Games-Launcher/legendary/releases/download/0.20.43/legendary_macOS_{arch}",
        "fce325ca0c6c7edd7aaed559ed3f09772689f7f259965ca9ba5fb90f4b5108eb",
        "c1515b989ce1c844cb3254c39562bb2d5cdac9e694ba2209f5a9a92f4a8f6b76",
    ),
}


def asset(name: str) -> tuple[str, str]:
    arch = platform.machine()
    path, arm, intel = TOOLS[name]
    digest = {"arm64": arm, "x86_64": intel}[arch]
    url = path.format(arch=arch, rust="aarch64" if arch == "arm64" else arch)
    return "https://github.com/" + url, digest


def _download(name: str, url: str, digest: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"})
    with urllib.request.urlopen(req, timeout=20) as response:
        data: bytes = response.read(64 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Checksum mismatch for {name}")
    return data


def _stage_tool(directory: Path, stage: Path, name: str) -> None:
    url, digest = asset(name)
    dest = directory / name
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
        dest.chmod(0o755)
        return
    data = _download(name, url, digest)
    tmp = stage / name
    tmp.write_bytes(data)
    tmp.chmod(0o755)


def install(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as stage:
        for name in TOOLS:
            _stage_tool(directory, Path(stage), name)
        for tmp in Path(stage).iterdir():
            tmp.replace(directory / tmp.name)


if __name__ == "__main__":
    install(Path(sys.argv[1]))
