"""Runtime discovery, consent, package integrity and per-prefix setup."""
import hashlib
import io
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from unifideck.services.download import rtp


@pytest.mark.parametrize(("setting", "edition"), [
    ("RTP=RPGVXAce", "VX Ace"), ("RTP = RPGVX", "VX"),
    ("RTP1=Standard", "XP"), ("RTP=", None), ("RTP1=Custom", None),
])
def test_detect_by_configuration(tmp_path, setting, edition):
    folder = tmp_path / "Game"
    folder.mkdir()
    (folder / "Game.rgss3a").touch()
    (folder / "GAME.ini").write_bytes(b"[Game]\r\nTitle=\x82\xa0\r\n" + setting.encode())
    assert rtp.detect(tmp_path) == edition


def test_legacy_full_package_needs_no_runtime(tmp_path):
    (tmp_path / "RPG_RT.ldb").touch()
    ini = tmp_path / "RPG_RT.ini"
    ini.write_text("[RPG_RT]\nFullPackageFlag=0")
    assert rtp.detect(tmp_path) == rtp.LEGACY
    ini.write_text("[RPG_RT]\nFullPackageFlag=1")
    assert rtp.detect(tmp_path) is None


def test_cache_requires_consent_and_valid_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(rtp, "cache", lambda: tmp_path)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("RTP/Setup.exe", b"MZ")
        archive.writestr("RTP/Setup-1.bin", b"assets")
    payload = data.getvalue()
    package = rtp.Package("rtp.zip", hashlib.sha256(payload).hexdigest(), "RTP/Setup.exe", "RTP/Setup-1.bin")
    fetch = Mock(side_effect=[io.BytesIO(payload), io.BytesIO(b"wrong")])
    monkeypatch.setattr(rtp.urllib.request, "urlopen", fetch)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(PermissionError):
        rtp.installer(package, work)
    fetch.assert_not_called()
    rtp.consent(package).touch()
    assert rtp.installer(package, work).read_bytes() == b"MZ"
    assert (work / "Setup-1.bin").read_bytes() == b"assets"
    rtp.installer(package, work)
    fetch.assert_called_once()
    (tmp_path / "rtp.zip").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="checksum"):
        rtp.installer(package, work)


@pytest.mark.asyncio
async def test_runtime_prompt_is_scoped_and_respects_decline(tmp_path, monkeypatch):
    (tmp_path / "Game.ini").write_text("[Game]\nRTP=RPGVXAce")
    monkeypatch.setattr(rtp, "cache", lambda: tmp_path)
    install = AsyncMock()
    monkeypatch.setattr(rtp, "install", install)
    item = SimpleNamespace(store="dlsite", game_id="RJ259845", install_path=str(tmp_path),
                           steam_app_id=10, proton_tool=None)
    states = []

    async def refresh(row):
        states.append(row.phase_message)
        if "license" in row.phase_message:
            assert not rtp.answer("dlsite:other", "VX Ace", True)
            assert rtp.answer("dlsite:RJ259845", "VX Ace", len(states) > 1)

    await rtp.after_warmup(item, refresh)
    install.assert_not_called()
    assert item.runtime_pending
    await rtp.after_warmup(item, refresh)
    install.assert_awaited_once()
    assert not item.runtime_pending
    assert states == ["rtp-license:VX Ace", "rtp-license:VX Ace", "rtp-install:VX Ace"]
    assert not item.phase_message


@pytest.mark.asyncio
async def test_repair_requires_matching_license_and_idle_prefix(tmp_path, monkeypatch):
    from unifideck.launcher.proton.infrastructure import wineserver_reap
    from unifideck.rpc.mixins import runtime

    (tmp_path / "Game.ini").write_text("[Game]\nRTP=RPGVXAce")
    rpc = runtime.RuntimeRPCMixin()
    rpc.sync_service = Mock()
    rpc.sync_service.get_game_info.return_value = {
        "store": "dlsite", "store_game_id": "RJ259845", "installed": True, "install_path": str(tmp_path),
    }
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(wineserver_reap, "prefix_wine_pids", Mock(side_effect=[[1], []]))
    install = AsyncMock()
    monkeypatch.setattr(rtp, "install", install)
    assert await rpc.repair_dependencies(10, "VX") == {"status": "license", "edition": "VX Ace"}
    assert await rpc.repair_dependencies(10, "VX Ace") == {"status": "busy"}
    install.assert_not_called()
    assert await rpc.repair_dependencies(10, "VX Ace") == {"status": "ready", "edition": "VX Ace"}
    install.assert_awaited_once_with("dlsite", "RJ259845", tmp_path, 10, "VX Ace", repair=True)
