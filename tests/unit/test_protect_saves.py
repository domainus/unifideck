"""Back up saves before operations that can replace or delete game files."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from unifideck.core.types import Result
from unifideck.rpc.mixins.download import DownloadRPCMixin
from unifideck.services.cloud_save import protect, safety
from unifideck.services.download.models import DownloadItem
from unifideck.services.download.worker import _WorkerMixin


@pytest.fixture
def backups(monkeypatch, tmp_path):
    root = tmp_path / "save_backups"
    monkeypatch.setattr(safety, "_backups_root", lambda: root)
    return root / "dlsite" / "RJ259845"


async def test_update_protects_rgss_slot_without_copying_game_or_links(tmp_path, backups):
    root = tmp_path / "Game"
    root.mkdir()
    (root / "Game.rgss3a").write_bytes(b"archive")
    slot = root / "Save01.rvdata2"
    slot.write_bytes(b"save")
    (root / "Save02.rvdata2").symlink_to(root / "Game.rgss3a")

    async def update(game_id, **kwargs):
        slot.unlink()

    item = DownloadItem(store="dlsite", game_id="RJ259845", install_path=str(root), is_update=True)
    await _WorkerMixin()._dispatch_install(item, SimpleNamespace(update_game=update), None, "key")
    assert not slot.exists()
    snapshot, = backups.iterdir()
    assert [f.name for f in snapshot.iterdir()] == [slot.name]
    assert (snapshot / slot.name).read_bytes() == b"save"


def _rpc(root: Path, store):
    rpc = DownloadRPCMixin()
    rpc.sync_service = Mock()
    rpc.sync_service.get_game_info.return_value = {
        "store": "dlsite", "store_game_id": "RJ259845", "install_path": str(root),
    }
    rpc.registry = SimpleNamespace(get_store=lambda _: store)
    rpc.services = Mock()
    rpc.services.download.get_queue.return_value = {"running": [], "queued": []}
    rpc.services.shortcut.get_entry_for_game_key = AsyncMock(return_value=None)
    return rpc


@pytest.mark.parametrize("operation", ["uninstall_game", "verify_installation"])
async def test_failed_copy_keeps_last_good_backup_and_blocks_operation(tmp_path, backups, monkeypatch, operation):
    saves = tmp_path / "save"
    saves.mkdir()
    slot = saves / "data"
    slot.write_bytes(b"before")
    first = await protect.protect_saves("dlsite", "RJ259845", install_path=str(tmp_path))
    slot.write_bytes(b"after")
    adapter = AsyncMock()
    rpc = _rpc(tmp_path, adapter)
    monkeypatch.setattr(protect.shutil, "copytree", Mock(side_effect=OSError("disk full")))
    with pytest.raises(RuntimeError, match=r"Save backup failed.*disk full"):
        await getattr(rpc, operation)(42)
    getattr(adapter, operation).assert_not_awaited()
    assert list(backups.iterdir()) == [first]
    assert (first / "data").read_bytes() == b"before"


async def test_uninstall_respects_custom_location_and_preserves_versions(tmp_path, backups, monkeypatch):
    custom = tmp_path / "custom"
    custom.mkdir()
    config = {"games.RJ259845.save_path": str(custom)}
    slot = custom / "slot.sav"
    (custom / "unrelated").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(safety, "_KEEP_BACKUPS", 2)
    for value in ("old", "recent"):
        slot.write_text(value)
        await protect.protect_saves("dlsite", "RJ259845", config=config)
    slot.write_text("last")

    async def uninstall(game_id, **kwargs):
        slot.unlink()
        return Result(success=True)

    rpc = _rpc(tmp_path, SimpleNamespace(uninstall_game=uninstall))
    rpc.config = config
    assert (await rpc.uninstall_game(42)).success
    snaps = sorted(backups.iterdir())
    assert [(snap / slot.name).read_text() for snap in snaps] == ["recent", "last"]
    assert all(not (snap / "unrelated").exists() for snap in snaps)


async def test_no_saves_no_snapshot(tmp_path, backups):
    assert await protect.protect_saves("dlsite", "RJ259845", install_path=str(tmp_path)) is None
    assert not backups.exists()


async def test_legacy_rpg_maker_only_copies_slots(tmp_path, backups):
    game = tmp_path / "game"
    game.mkdir()
    (game / "RPG_RT.ldb").touch()
    (game / "Save01.lsd").write_bytes(b"legacy")
    (game / "Map0001.lmu").touch()
    snapshot = await protect.protect_saves("dlsite", "RJ259845", install_path=str(game))
    assert [f.name for f in snapshot.iterdir()] == ["Save01.lsd"]


async def test_refuses_recursive_backup(tmp_path, backups):
    with pytest.raises(RuntimeError, match="Save location contains"):
        await protect.protect_saves("dlsite", "RJ259845", config={"games.RJ259845.save_path": str(tmp_path)})
    assert not backups.exists()


def test_same_second_backups_do_not_merge_deleted_slots(tmp_path, backups):
    saves = tmp_path / "saves"
    saves.mkdir()
    (saves / "slot1.sav").write_text("one")
    first = safety.snapshot_backup(saves, "dlsite", "RJ259845", now=1700000000.0)
    (saves / "slot1.sav").unlink()
    (saves / "slot2.sav").write_text("two")
    second = safety.snapshot_backup(saves, "dlsite", "RJ259845", now=1700000000.0)

    assert first is not None
    assert second is not None
    assert first != second
    assert [f.name for f in first.iterdir()] == ["slot1.sav"]
    assert [f.name for f in second.iterdir()] == ["slot2.sav"]
