"""Run scoped scripts in the current macOS Ardia profile."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
from pathlib import Path
from typing import Any

from unifideck.auth.edge_browser.mac_store import default_app


def cli_path() -> str | None:
    if platform.system() != "Darwin" or os.getenv("UNIFIDECK_RUNTIME") != "millennium":
        return None
    cli = shutil.which("ardia", path=os.pathsep.join([
        str(Path.home() / ".local/bin"), os.environ.get("PATH", ""),
    ]))
    app = default_app() if cli else None
    return cli if app and app.name == "Ardia.app" else None


async def run(cli: str, script: str, timeout_seconds: int = 245) -> Any:
    """Return only the script result. Browser diagnostics can include private URLs."""
    try:
        proc = await asyncio.create_subprocess_exec(
            cli, "browse", "script", "--json", "--timeout", f"{timeout_seconds}s", "-e", script,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout_seconds + 5)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            return None
        result = json.loads(output)
        if not result["success"]:
            return None
        return result["data"]["value"]
    except (OSError, TimeoutError, ValueError, KeyError, TypeError, AttributeError):
        return None
