"""Playtime RPC mixin for Plugin class.
"""
from __future__ import annotations

from typing import Any

from unifideck.rpc.errors import RpcError


class PlaytimeRPCMixin:
    """Per-game and aggregate playtime queries."""

    services: Any

    def _require_playtime(self) -> Any:
        """Return PlaytimeService or raise ``service_unavailable``."""
        svc = getattr(self.services, "playtime", None)
        if svc is None:
            raise RpcError("service_unavailable", service="playtime")
        return svc

    async def get_playtime(self, store: str, game_id: str) -> Any:
        """Return playtime data for a specific game.

        Real method is :meth:`PlaytimeService.get_playtime` (see
        handler twin for the rationale).
        """
        return await self._require_playtime().get_playtime(store, game_id)

    async def get_all_playtimes(self) -> Any:
        """Return cumulative playtime and last-played timestamps for every tracked game.

        Consumed by ``overview-enrichment.ts`` so Steam's in-memory ``AppOverview``
        (library sidebar, Home shelf, Steam-Enhanced play bar, and Last Played sort)
        keeps Unifideck's tracked playtime across Steam restarts and plugin updates,
        where Steam's own ``GetPlaytime`` returns 0 for non-Steam shortcuts.
        """
        return await self._require_playtime().get_all_playtimes()
