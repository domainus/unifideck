"""CloudSaveRPCMixin — manual cloud-save status / pull / push.

Powers the cloud-save icon button next to the custom Play button. Three RPCs:

* ``get_cloud_save_status`` — out-of-band (possibly slow) status: whether the
  game has local/cloud saves, the resolved save path, native cloud support, and
  the auto-pull/auto-push config. Fetched off the render hot path.
* ``cloud_save_pull`` — manual "Download cloud save" → ``sync_down(force=True)``.
  ``force`` overrides the store CLI's "local is newer, skip" so an explicit pull
  always lands (fixes the "can't pull after playing" case).
* ``cloud_save_push`` — manual "Upload local save" → ``sync_up``. Inherits all
  ``safety.py`` wipe-protection guards and the existing conflict-modal flow.

Reaches the live ``CloudSaveService`` via ``self.services.cloudsave`` (the same
pattern ``LaunchRPCMixin.list_save_folder`` uses).
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from unifideck.rpc import RpcError

# Strong refs to fire-and-forget sync tasks so the GC can't collect them
# mid-flight (RUF006). The done-callback discards each when it settles.
_SYNC_TASKS: set[asyncio.Task[Any]] = set()


def _spawn(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _SYNC_TASKS.add(task)
    task.add_done_callback(_SYNC_TASKS.discard)


class CloudSaveRPCMixin:
    """Manual cloud-save status + pull/push RPC surface."""

    services: Any
    config: Any

    def _cloudsave(self) -> Any:
        svc = getattr(self.services, "cloudsave", None)
        if svc is None:
            raise RpcError("service_unavailable", service="cloudsave")
        return svc

    async def get_cloud_save_status(self, store: str, game_id: str) -> Any:
        """Return cloud-save status for the button (see module docstring)."""
        return await self._cloudsave().get_cloud_status(store, game_id)

    async def cloud_save_pull(
        self, store: str, game_id: str, force: bool = True,
    ) -> Any:
        """Start a manual cloud→local download. ``force`` defaults True.

        Fire-and-forget: a cloud sync can take many seconds (gogdl/legendary +
        network), which would exceed the RPC client's patience and surface a
        false "failed" even though the sync succeeds. So we kick it off as a
        background task and return immediately — the result is delivered via the
        ``CLOUD_SYNC_DOWN_COMPLETE``/``_FAILED`` events the frontend watches.
        """
        _spawn(self._cloudsave().sync_down(store, game_id, force=force))
        return {"started": True}

    async def cloud_save_push(self, store: str, game_id: str) -> Any:
        """Start a manual local→cloud upload (fire-and-forget; see pull).

        Keeps all safety guards; result arrives via ``CLOUD_SYNC_UP_*`` events.
        """
        _spawn(self._cloudsave().sync_up(store, game_id))
        return {"started": True}

    async def set_game_save_path(
        self, store: str, game_id: str, path: str,
    ) -> Any:
        """Persist a manual save-location override for one game.

        Writes ``games.<game_id>.save_path``, the highest-priority tier in
        ``get_local_save_dir`` — so it wins over all auto-detection from now on.
        Use when auto-detection couldn't find where a game keeps its saves.
        An empty ``path`` clears the override.
        """
        if not store or not game_id:
            raise RpcError("invalid_args", store=store, game_id=game_id)
        cleaned = os.path.expanduser(path.strip()) if path else ""  # noqa: ASYNC240  # pure string op, no I/O — never blocks
        if cleaned and not await asyncio.to_thread(os.path.isdir, cleaned):
            raise RpcError("path_not_found", path=cleaned)
        self.config.set(f"games.{game_id}.save_path", cleaned)
        return {"success": True, "store": store, "game_id": game_id, "save_path": cleaned}

    async def get_iroh_sync_status(self) -> Any:
        """Return status of the local ``unifideck-iroh`` peer save sync daemon."""
        return await self._cloudsave().iroh_client().status()

    async def set_iroh_sync_config(
        self, enabled: bool | None = None, scope: str | None = None,
    ) -> Any:
        """Enable/disable iroh peer save sync or switch store scope (all/fallback)."""
        return await self._cloudsave().iroh_client().set_config(
            enabled=enabled, scope=scope,
        )

    async def create_iroh_pairing(self) -> Any:
        """Create a new iroh save-sync document and return its pairing ticket."""
        try:
            res = await self._cloudsave().iroh_client().create_pairing()
            status = await self._cloudsave().iroh_client().status()
            return {"success": True, **res, "status": status}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def join_iroh_pairing(self, ticket: str) -> Any:
        """Join an existing iroh save-sync group using a pairing ticket."""
        try:
            res = await self._cloudsave().iroh_client().join_pairing(ticket)
            status = await self._cloudsave().iroh_client().status()
            return {"success": True, **res, "status": status}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def leave_iroh_pairing(self) -> Any:
        """Leave the current iroh save-sync group on this device."""
        try:
            status = await self._cloudsave().iroh_client().leave_pairing()
            return {"success": True, "status": status}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def discover_iroh_peers(self) -> Any:
        """Scan the LAN for nearby paired iroh peers (TrueNAS seed or other Decks)."""
        try:
            peers = await self._cloudsave().iroh_client().discover_peers()
            return {"success": True, "peers": peers}
        except Exception as exc:
            return {"success": False, "peers": [], "error": str(exc)}

    async def open_iroh_pin_pairing(self) -> Any:
        """Open a temporary 3-minute 6-digit PIN pairing window on this device."""
        try:
            session = await self._cloudsave().iroh_client().open_pin_pairing()
            return {"success": True, "session": session}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def join_iroh_by_pin(
        self, host: str, port: int = 9877, pin: str = "",
    ) -> Any:
        """Join a nearby or remote iroh peer using its 6-digit pairing PIN."""
        try:
            res = await self._cloudsave().iroh_client().join_by_pin(host, port, pin)
            status = await self._cloudsave().iroh_client().status()
            return {"success": True, **res, "status": status}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def open_iroh_web_pairing(self) -> Any:
        """Open a 3-minute QR/browser companion pairing page on this device."""
        try:
            web = await self._cloudsave().iroh_client().open_web_pairing()
            return {"success": True, "web": web}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    async def list_iroh_steam_games(self) -> Any:
        """List installed native Steam games alongside their iroh tracking state."""
        from unifideck.services.cloud_save.iroh_steam_games import (
            detect_steam_cloud_apps,
            discover_installed_steam_games,
            load_tracked_steam_games,
        )

        cloudsave = self._cloudsave()

        def _collect() -> list[dict[str, Any]]:
            installed = discover_installed_steam_games()
            tracked = load_tracked_steam_games()
            installed_ids = [str(g["app_id"]) for g in installed]
            cloud_ids = detect_steam_cloud_apps(installed_ids)
            rows: list[dict[str, Any]] = []
            seen: set[str] = set()
            for game in installed:
                aid = str(game["app_id"])
                seen.add(aid)
                t_rec = tracked.get(aid)
                save_path = (
                    cloudsave.get_local_save_dir("steam", aid) if t_rec else ""
                )
                rows.append({
                    "app_id": aid,
                    "title": str(game["title"]),
                    "installed": True,
                    "tracked": t_rec is not None,
                    "has_steam_cloud": aid in cloud_ids,
                    "save_path": save_path or str((t_rec or {}).get("save_path") or ""),
                })
            for aid, t_rec in tracked.items():
                if aid not in seen:
                    rows.append({
                        "app_id": aid,
                        "title": str(t_rec.get("title") or f"Steam App {aid}"),
                        "installed": False,
                        "tracked": True,
                        "has_steam_cloud": aid in cloud_ids,
                        "save_path": str(t_rec.get("save_path") or ""),
                    })
            rows.sort(
                key=lambda r: (
                    not bool(r["tracked"]),
                    bool(r["has_steam_cloud"]),
                    str(r["title"]).lower(),
                ),
            )
            return rows

        games = await asyncio.to_thread(_collect)
        return {"success": True, "games": games}

    async def set_iroh_steam_game_tracked(
        self,
        app_id: str,
        tracked: bool,
        title: str = "",
        save_path: str = "",
    ) -> Any:
        """Enable/disable iroh save sync for a manually selected native Steam game."""
        from unifideck.services.cloud_save.iroh_steam_games import (
            set_tracked_steam_game,
        )

        record = await asyncio.to_thread(
            set_tracked_steam_game,
            app_id,
            tracked,
            title=title,
            save_path=save_path,
            config=self.config,
        )
        resolved = (
            await asyncio.to_thread(
                self._cloudsave().get_local_save_dir, "steam", str(app_id),
            )
            if tracked
            else ""
        )
        return {"success": True, **record, "save_path": resolved or record.get("save_path", "")}

    async def list_iroh_save_history(self, store: str, game_id: str) -> Any:
        """List recent save snapshots stored in iroh for ``store:game_id``."""
        try:
            versions = await self._cloudsave().iroh_client().list_save_history(
                store, str(game_id),
            )
            return {"success": True, "versions": versions}
        except Exception as exc:
            return {"success": False, "error": str(exc), "versions": []}

    async def restore_iroh_save_version(
        self, store: str, game_id: str, archive_hash: str,
    ) -> Any:
        """Restore a specific historical iroh save snapshot (with pre-restore backup)."""
        from unifideck.services.cloud_save import safety

        cloudsave = self._cloudsave()
        local_dir = await asyncio.to_thread(
            cloudsave.get_local_save_dir, store, str(game_id),
        )
        if not local_dir:
            return {"success": False, "error": "Save folder not resolved"}
        try:
            await asyncio.to_thread(
                safety.snapshot_backup, local_dir, store, str(game_id),
            )
            res = await cloudsave.iroh_client().restore_save_version(
                store, str(game_id), local_dir, archive_hash,
            )
            return {"success": True, **res}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # no-frontend-caller: daemon observability RPC queried by diagnostics/tooling
    async def get_iroh_metrics(self) -> Any:
        """Fetch live iroh storage/snapshot metrics from the local daemon."""
        try:
            data = await self._cloudsave().iroh_client().get_metrics()
            return {"success": True, **data}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # no-frontend-caller: manual maintenance RPC for iroh history/blob pruning
    async def run_iroh_gc(self) -> Any:
        """Trigger manual history/blob garbage collection on the local iroh daemon."""
        try:
            report = await self._cloudsave().iroh_client().run_gc()
            return {"success": True, **report}
        except Exception as exc:
            return {"success": False, "error": str(exc)}
