"""Last clean Proton exit per store title. Peer profiles are advice, never commands."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from unifideck.config.config_persistence import atomic_write_json

_TOOL = re.compile(r"[\w .()+-]{1,120}")


def profile_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def profile_path(key: str) -> Path:
    return Path.home() / ".local/share/unifideck/compatibility" / profile_id(key) / "profile.json"


def read_profile(path: Path, key: str) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or path.stat().st_size > 4096:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("game") != key:
            return None
        tool, fixes = data["tool"], data["fixes"]
        if not isinstance(tool, str) or not _TOOL.fullmatch(tool):
            return None
        if not isinstance(fixes, list) or not all(isinstance(f, str) and _TOOL.fullmatch(f) for f in fixes):
            return None
        return {"tool": tool, "fixes": fixes, "timestamp": int(data["timestamp"])}
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return None


def remember(plan: Any) -> None:
    tool = getattr(plan.state, "proton_tool_id", None)
    if not isinstance(tool, str) or not _TOOL.fullmatch(tool):
        return
    try:
        key = plan.context.game_key
        atomic_write_json(profile_path(key), {
            "game": key, "tool": tool, "fixes": _fixes(plan), "timestamp": int(time.time()),
        })
    except Exception:
        logging.getLogger(__name__).debug("Could not remember launch settings", exc_info=True)


def _fixes(plan: Any) -> list[str]:
    from unifideck.launcher.proton.infrastructure.prefix_layout import normalize_prefix_root

    root = normalize_prefix_root(plan.prefix_path)
    fixes = []
    for flag in ("PROTON_USE_WINED3D", "PROTON_NO_ESYNC", "PROTON_NO_FSYNC"):
        if plan.env.get(flag) == "1":
            fixes.append(flag)
    if plan.env.get("PROTON_USE_XALIA") == "0":
        fixes.append("Xalia off")
    if plan.env.get("LANG", "").startswith("ja_JP"):
        fixes.append("ja_JP")
    log = root / "winetricks.log"
    if log.is_file() and not log.is_symlink():
        with log.open(encoding="utf-8", errors="ignore") as stream:
            verbs = stream.read(65536).splitlines()
        fixes.extend(sorted({v for v in verbs if re.fullmatch(
            r"vcrun[0-9]{4}|dotnet(?:desktop)?[0-9]+(?:sp1)?|d3dx9_[0-9]+|d3dcompiler_[0-9]+|fakejapanese|xact", v,
        )}))
    for marker in root.glob(".unifideck-rtp-*"):
        from unifideck.services.download.rtp import PACKAGES

        fixes.extend(f"RPG Maker {name} RTP" for name, pkg in PACKAGES.items() if marker.name.endswith(pkg.sha256))
    return fixes


async def exchange(client: Any, key: str, action: str) -> dict[str, Any] | None:
    """Copy just the profile, never a prefix or saves. Do not overwrite a local success."""
    import asyncio
    import tempfile

    if not client.is_active():
        raise ValueError("Pair devices first")
    identifier = profile_id(key)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "profile.json"
        if action == "share":
            local = await asyncio.to_thread(read_profile, profile_path(key), key)
            if not local:
                raise ValueError("No successful launch recorded")
            await asyncio.to_thread(atomic_write_json, path, {"game": key, **local})
            await client.push_save("unifideck-compat", identifier, tmp)
            return local
        if action != "peer":
            raise ValueError("Unknown profile action")
        await client.pull_save("unifideck-compat", identifier, tmp)
        return await asyncio.to_thread(read_profile, path, key)
