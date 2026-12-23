"""Store-independent ZIP import, publication and recovery."""
from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from unifideck.rpc.errors import RpcError
from unifideck.rpc.mixins.download import DownloadRPCMixin
from unifideck.services.download.models import DownloadItem
from unifideck.services.download.worker import _WorkerMixin
from unifideck.stores.dlsite.install import DlsiteInstaller
from unifideck.stores.dlsite.store import DlsiteStore
from unifideck.stores.jastusa.install import JastUsaInstaller
from unifideck.stores.shared import archive_extract
from unifideck.stores.shared.zip_install import staged_install


@pytest.fixture(params=["dlsite", "jastusa"])
def installer(request, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    options = {
        "api": None, "default_install_root": str(tmp_path / "Games"),
        "download_dir": str(tmp_path / "staging"),
    }
    if request.param == "dlsite":
        return DlsiteInstaller(**options, work_lookup=None)
    return JastUsaInstaller(**options, auth=None, game_lookup=None, library_refresher=None)


@pytest.fixture
def archive(tmp_path):
    source = tmp_path / "Game.ZIP"
    with zipfile.ZipFile(source, "w") as package:
        package.writestr("Game/Game.exe", b"MZgame")
        package.writestr("Game/Game.ini", b"[Game]\nRTP=RPGVXAce")
        package.writestr("Game/audio.ogg", b"music")
    return source


async def test_local_install_uses_no_store_session_or_destructive_source_move(archive, installer):
    original = archive.read_bytes()
    outcome = await installer.install_game("123", local_archive=str(archive))
    assert outcome.success
    assert Path(outcome.metadata["exe_path"]).read_bytes() == b"MZgame"  # noqa: ASYNC240
    assert installer.get_install_info("123")["install_path"] == outcome.install_path
    assert archive.read_bytes() == original
    duplicate = await installer.install_game("123", local_archive=str(archive))
    assert not duplicate.success
    assert Path(outcome.metadata["exe_path"]).is_file()  # noqa: ASYNC240


async def test_missing_or_replaced_archive_is_not_downloaded_instead(archive, installer):
    archive.write_bytes(b"<html>login</html>")
    outcome = await installer.install_game("123", local_archive=str(archive))
    assert not outcome.success and "ZIP" in outcome.error
    assert not installer.get_install_info("123")
    assert archive.is_file()


async def test_resume_skips_only_verified_members(archive, installer, tmp_path, monkeypatch):
    real = archive_extract._extract_zip_member

    def interrupt(zf, member, *args):
        if member.filename.endswith("ogg"):
            raise asyncio.CancelledError
        real(zf, member, *args)

    monkeypatch.setattr(archive_extract, "_extract_zip_member", interrupt)
    with pytest.raises(asyncio.CancelledError):
        await installer.install_game("123", local_archive=str(archive))
    assert not installer.get_install_info("123")
    assert not list((tmp_path / "Games").iterdir())
    partial = next((tmp_path / "staging").rglob("Game.exe"))
    partial.write_bytes(b"xxxxxx")
    valid = partial.with_name("Game.ini").stat()
    monkeypatch.setattr(archive_extract, "_extract_zip_member", real)
    outcome = await installer.install_game("123", local_archive=str(archive))
    assert outcome.success
    game = Path(outcome.metadata["exe_path"])
    assert game.read_bytes() == b"MZgame"  # noqa: ASYNC240
    assert game.with_name("Game.ini").stat().st_mtime_ns == valid.st_mtime_ns
    assert game.with_name("audio.ogg").read_bytes() == b"music"


async def test_transient_network_loss_preserves_staged_parts(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    part = staging / "game.zip.part"
    with pytest.raises(ConnectionResetError):
        async with staged_install(staging, None):
            part.write_bytes(b"PK")
            raise ConnectionResetError
    assert part.read_bytes() == b"PK"
    with pytest.raises(ValueError):
        async with staged_install(staging, None):
            raise ValueError("invalid archive")
    assert not staging.exists()


async def test_archive_rpc_checks_library_and_persists_selection(archive, tmp_path, monkeypatch):
    host = DownloadRPCMixin()
    game = SimpleNamespace(store_game_id="RJ123", title="Example", installed=False)
    host.sync_service = Mock()
    host.sync_service.get_games_by_store.return_value = [game]
    add = AsyncMock(return_value=SimpleNamespace(success=True, error=None))
    host.services = SimpleNamespace(download=SimpleNamespace(add=add))
    opts = {"local_archive": str(archive)}
    with pytest.raises(RpcError):
        await host.install_game("dlsite", "RJ999", opts)
    with pytest.raises(RpcError):
        await host.install_game("gog", "123", opts)
    add.assert_not_called()
    assert (await host.install_game("dlsite", "RJ123", opts))["success"]
    args = add.await_args.kwargs.copy()
    assert args.pop("required_bytes") == 6 + len(b"[Game]\nRTP=RPGVXAce") + 5
    restored = DownloadItem.from_dict(DownloadItem(**args).to_dict())
    assert restored.local_archive == str(archive)

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    restored.install_path = str(tmp_path / "Games")
    store = DlsiteStore.__new__(DlsiteStore)
    store._installer = DlsiteInstaller(
        api=None, default_install_root=restored.install_path, download_dir=str(tmp_path / "staging"),
        work_lookup=None,
    )
    result = await _WorkerMixin()._dispatch_install(restored, store, AsyncMock(), "dlsite:RJ123")
    assert result.success
    assert Path(result.metadata["exe_path"]).is_file()  # noqa: ASYNC240
