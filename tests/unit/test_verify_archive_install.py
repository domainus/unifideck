"""The Downloads action repairs paths only, without deleting game data."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.rpc.errors import RpcError
from unifideck.rpc.mixins.download import DownloadRPCMixin
from unifideck.services.shortcut.games_map import GameMapEntry
from unifideck.stores.shared.install_markers import ArchiveStoreMixin, InstallMarkerStore


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "Games" / "Example"
    root.mkdir(parents=True)
    (root / "Save01.rvdata2").write_bytes(b"save data")
    old_path = str(root / "Old.exe")
    markers = InstallMarkerStore("dlsite_installed")
    markers.save("RJ123", {"title": "Example", "install_path": str(root),
                           "exe_path": old_path, "installed_revision": "2026"})
    adapter = ArchiveStoreMixin()
    adapter._installer = SimpleNamespace(_markers=markers)
    rpc = DownloadRPCMixin()
    rpc.sync_service = MagicMock()
    rpc.sync_service.get_game_info.return_value = {
        "store": "dlsite", "store_game_id": "RJ123", "installed": True,
        "install_path": str(root), "exe_path": old_path,
    }
    rpc.registry = MagicMock()
    rpc.registry.get_store.return_value = adapter
    rpc.services = MagicMock()
    rpc.services.download.get_queue.return_value = {"running": [], "queued": []}
    shortcut = rpc.services.shortcut
    shortcut.get_entry_for_game_key = AsyncMock(return_value=GameMapEntry(old_path, str(root), 12))
    shortcut.mark_installed = AsyncMock(return_value=12)
    return rpc, root, markers, shortcut


@pytest.mark.asyncio
async def test_verify_repairs_stale_executable_and_map_without_touching_saves(archive):
    rpc, root, markers, shortcut = archive
    target = root / "Game.exe"
    target.write_bytes(b"MZ" + bytes(512))
    assert await rpc.verify_installation(12) == {"status": "repaired"}
    shortcut.mark_installed.assert_awaited_once_with("dlsite", "RJ123", str(target), str(root))
    record = markers.load("RJ123")
    assert record["exe_path"] == str(target)
    assert record["installed_revision"] == "2026"
    assert (root / "Save01.rvdata2").read_bytes() == b"save data"


@pytest.mark.asyncio
async def test_verify_healthy_install_is_read_only(archive):
    rpc, root, markers, shortcut = archive
    (root / "Old.exe").write_bytes(b"MZ" + bytes(512))
    marker = markers.marker_path("RJ123")
    before = marker.stat().st_ino
    assert await rpc.verify_installation(12) == {"status": "verified"}
    shortcut.mark_installed.assert_not_awaited()
    assert marker.stat().st_ino == before


@pytest.mark.asyncio
async def test_verify_does_not_adopt_external_symlink_or_delete_a_save(archive):
    rpc, root, markers, shortcut = archive
    other = root.parent / "Other.exe"
    other.write_bytes(b"MZ" + bytes(512))
    (root / "Game.exe").symlink_to(other)
    before = markers.load("RJ123")
    assert await rpc.verify_installation(12) == {"status": "missing"}
    shortcut.mark_installed.assert_not_awaited()
    assert markers.load("RJ123") == before
    assert (root / "Save01.rvdata2").read_bytes() == b"save data"


@pytest.mark.asyncio
async def test_verify_defers_queued_updates(archive):
    rpc, _, _, shortcut = archive
    rpc.services.download.get_queue.return_value["queued"] = [{"store": "dlsite", "game_id": "RJ123"}]
    with pytest.raises(RpcError, match="already_running"):
        await rpc.verify_installation(12)
    shortcut.mark_installed.assert_not_awaited()
