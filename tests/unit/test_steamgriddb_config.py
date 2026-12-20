"""Tests for opt-in, API-key-gated, per-store SteamGridDB artwork retrieval."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from unifideck.config import ConfigManager
from unifideck.rpc.mixins.ui import UIRPCMixin
from unifideck.services.artwork.service import ArtworkService

_APP = -1234567890


class _FakeCache:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], object] = {}
        self.cleared: list[str] = []

    def get(self, cache: str, key: str):
        return self.store.get((cache, key))

    def set(self, cache: str, key: str, value, *, flush: bool = True) -> None:
        self.store[(cache, key)] = value

    def flush(self, cache: str) -> None:
        pass

    def clear(self, cache: str) -> None:
        self.cleared.append(cache)
        for k in [k for k in self.store if k[0] == cache]:
            del self.store[k]


class _FakeUIHost(UIRPCMixin):
    def __init__(self, config: ConfigManager, cache: _FakeCache) -> None:
        self.config = config
        self.cache = cache
        self.services = MagicMock()
        self.sync_service = MagicMock()


def _config(tmp_path: Path) -> ConfigManager:
    defaults = Path(__file__).resolve().parents[2] / "defaults" / "config.json"
    return ConfigManager(
        defaults_path=str(defaults),
        user_path=str(tmp_path / "user_config.json"),
    )


def _artwork_service(tmp_path: Path, cfg: ConfigManager) -> tuple[ArtworkService, list[tuple[str, set[str]]]]:
    svc = ArtworkService(
        bus=MagicMock(),
        cache=_FakeCache(),
        grid_dir=str(tmp_path),
        config=cfg,
    )

    async def _noop(*_a, **_k):
        return None

    sgdb_calls: list[tuple[str, set[str]]] = []

    async def _record_sgdb(title, app_id, result, sources, only_kinds=None):
        sgdb_calls.append((title, set(only_kinds or ())))
        result["icon"] = True
        result["logo"] = True
        sources["icon"] = "SGDB"
        sources["logo"] = "SGDB"

    svc._fill_from_store = _noop  # type: ignore[method-assign]
    svc._fill_from_steam_cdn = _noop  # type: ignore[method-assign]
    svc._fill_from_sgdb = _record_sgdb  # type: ignore[method-assign]
    return svc, sgdb_calls


@pytest.mark.asyncio
async def test_sgdb_disabled_by_default_and_never_uses_hardcoded_key(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    svc, calls = _artwork_service(tmp_path, cfg)
    assert svc._effective_sgdb_api_key() == ""
    assert svc._sgdb_allowed_for("gog") is False

    await svc.fetch_artwork(_APP, "gog", "1", "Cyberpunk 2077")
    assert calls == []


@pytest.mark.asyncio
async def test_sgdb_requires_both_api_key_and_opt_in_and_respects_per_store_toggle(
    tmp_path: Path,
) -> None:
    cfg = _config(tmp_path)
    svc, calls = _artwork_service(tmp_path, cfg)

    # API key alone without opt-in must still skip SGDB.
    cfg.set("artwork.steamgriddb_api_key", "test-key-9999")
    assert svc._sgdb_allowed_for("dlsite") is False
    await svc.fetch_artwork(_APP, "dlsite", "RJ1", "Test Title", force=True)
    assert calls == []

    # Opt-in + API key enables SGDB for every store by default.
    cfg.set("artwork.steamgriddb_enabled", True)
    assert svc._sgdb_allowed_for("dlsite") is True
    assert svc._sgdb_allowed_for("jastusa") is True
    await svc.fetch_artwork(_APP, "jastusa", "J1", "Steins;Gate", force=True)
    assert len(calls) == 1
    assert {"icon", "logo", "grid", "grid_l", "hero"} == calls[0][1]

    # Disabling one store skips only that store while other stores keep working.
    cfg.set("artwork.steamgriddb_stores", {"dlsite": False, "gog": True})
    assert svc._sgdb_allowed_for("dlsite") is False
    assert svc._sgdb_allowed_for("gog") is True
    await svc.fetch_artwork(_APP, "dlsite", "RJ2", "Disabled Store Title", force=True)
    assert len(calls) == 1
    await svc.fetch_artwork(_APP, "gog", "G2", "Enabled Store Title", force=True)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_rpc_blocks_enabling_without_api_key_and_masks_key(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cache = _FakeCache()
    host = _FakeUIHost(cfg, cache)

    # Initial state: disabled, no key.
    init = await host.get_steamgriddb_config()
    assert init["has_api_key"] is False
    assert init["enabled"] is False
    assert init["masked_api_key"] == ""

    # Trying to enable without a key is rejected cleanly.
    rejected = await host.set_steamgriddb_config(enabled=True)
    assert rejected["success"] is False
    assert rejected["error"] == "api_key_required"
    assert rejected["enabled"] is False

    # Saving a key masks it and never echoes raw secret back.
    saved = await host.set_steamgriddb_config(api_key="test-key-5678")
    assert saved["success"] is True
    assert saved["has_api_key"] is True
    assert saved["masked_api_key"] == "••••••5678"
    assert "test-key" not in str(saved)
    assert saved["enabled"] is False

    # Now enabling succeeds and clears artwork_attempts for backfill.
    enabled = await host.set_steamgriddb_config(enabled=True, stores={"dlsite": False})
    assert enabled["success"] is True
    assert enabled["enabled"] is True
    assert enabled["stores"] == {"dlsite": False}
    assert "artwork_attempts" in cache.cleared

    # Clearing the key automatically disables retrieval.
    cleared = await host.set_steamgriddb_config(api_key="")
    assert cleared["has_api_key"] is False
    assert cleared["enabled"] is False
