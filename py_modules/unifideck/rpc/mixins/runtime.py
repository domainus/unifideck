"""Runtime management by installed shortcut ID, never a client-supplied path."""
from __future__ import annotations

import asyncio
import platform
from pathlib import Path
from typing import Any

from unifideck.launcher.wrapper_stores import is_wrapper_store
from unifideck.services.download import rtp, windows_deps


def _repair_prompt(edition: str | None, packages: str, accepted_edition: str) -> dict[str, str] | None:
    if not edition and not packages:
        return {"status": "none"}
    choices = ("2000", "2003") if edition == rtp.LEGACY else (edition,)
    if not accepted_edition or accepted_edition not in (*choices, packages):
        result = {"status": "license", "edition": edition or packages}
        if edition and packages:
            result["packages"] = packages
        return result
    return None


async def _can_repair(mac: bool, app_id: int, store: str) -> bool:
    from unifideck.services.shortcut import notproton

    if is_wrapper_store(store):
        return False
    if mac:
        return bool(await asyncio.to_thread(notproton.repair_tool, app_id))
    return platform.system() == "Linux"


async def _prefix_busy(mac: bool, app_id: int, game_id: str) -> bool:
    from unifideck.launcher.proton.infrastructure.prefix_layout import game_prefix_root
    from unifideck.launcher.proton.infrastructure.wineserver_reap import prefix_wine_pids
    from unifideck.services.shortcut import notproton

    if mac:
        return bool(await asyncio.to_thread(notproton.prefix_busy, app_id))
    return bool(await asyncio.to_thread(prefix_wine_pids, game_prefix_root(game_id)))


class RuntimeRPCMixin:
    sync_service: Any

    async def respond_runtime_license(self, store: str, game_id: str, edition: str, accepted: bool) -> bool:
        return rtp.answer(f"{store}:{game_id}", edition, accepted)

    async def repair_dependencies(self, app_id: int, accepted_edition: str = "") -> dict[str, str]:
        from unifideck.rpc.mixins.download import DownloadRPCMixin
        from unifideck.services.cloud_save.protect import protect_saves

        row = self.sync_service.get_game_info(app_id)
        if not row or not row.get("installed") or not row.get("install_path"):
            return {"status": "missing"}
        store, game_id = DownloadRPCMixin._validate_pair(row["store"], row["store_game_id"])
        from unifideck.services.shortcut import notproton
        mac = notproton.mac_millennium()
        if not await _can_repair(mac, app_id, store):
            return {"status": "unsupported"}
        root = Path(row["install_path"])
        if not await asyncio.to_thread(root.is_dir):
            return {"status": "missing"}
        edition = await asyncio.to_thread(rtp.detect, root)
        packages = await asyncio.to_thread(windows_deps.suggest, root, store, row.get("exe_path"))
        if prompt := _repair_prompt(edition, packages, accepted_edition):
            return prompt
        if await _prefix_busy(mac, app_id, game_id):
            return {"status": "busy"}
        await protect_saves(store, game_id, title=row.get("title", ""), config=getattr(self, "config", None),
                            cache=getattr(self, "cache", None), install_path=str(root))
        await rtp.install(store, game_id, root, app_id, accepted_edition, repair=True)
        return {"status": "ready", "edition": accepted_edition}
