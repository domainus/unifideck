"""Runtime management by installed shortcut ID, never a client-supplied path."""
from __future__ import annotations

import asyncio
import platform
from pathlib import Path
from typing import Any

from unifideck.launcher.wrapper_stores import is_wrapper_store
from unifideck.services.download import rtp


class RuntimeRPCMixin:
    sync_service: Any

    async def respond_runtime_license(self, store: str, game_id: str, edition: str, accepted: bool) -> bool:
        return rtp.answer(f"{store}:{game_id}", edition, accepted)

    async def repair_dependencies(self, app_id: int, accepted_edition: str = "") -> dict[str, str]:
        from unifideck.launcher.proton.infrastructure.prefix_layout import game_prefix_root
        from unifideck.launcher.proton.infrastructure.wineserver_reap import prefix_wine_pids
        from unifideck.rpc.mixins.download import DownloadRPCMixin

        row = self.sync_service.get_game_info(app_id)
        if not row or not row.get("installed") or not row.get("install_path"):
            return {"status": "missing"}
        store, game_id = DownloadRPCMixin._validate_pair(row["store"], row["store_game_id"])
        if platform.system() != "Linux" or is_wrapper_store(store):
            return {"status": "unsupported"}
        root = Path(row["install_path"])
        if not await asyncio.to_thread(root.is_dir):
            return {"status": "missing"}
        edition = await asyncio.to_thread(rtp.detect, root)
        if not edition:
            return {"status": "none"}
        choices = ("2000", "2003") if edition == rtp.LEGACY else (edition,)
        if accepted_edition not in choices:
            return {"status": "license", "edition": edition}
        if await asyncio.to_thread(prefix_wine_pids, game_prefix_root(game_id)):
            return {"status": "busy"}
        await rtp.install(store, game_id, root, app_id, accepted_edition, repair=True)
        return {"status": "ready", "edition": accepted_edition}
