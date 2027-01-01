"""Only known game dependencies should be offered, installed and backed up."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from unifideck.launcher.proton.handlers import jp_compat
from unifideck.services.download import rtp, windows_deps


@pytest.mark.parametrize("store", ["dlsite", "jastusa", "dmm", "selfhosted"])
def test_softdenchi_dependencies_follow_the_executable(tmp_path, monkeypatch, store):
    exe = tmp_path / "AnotherTitle.exe"
    exe.write_bytes(b"MZ\0MFC42.DLL\0SdWrap\0soft-denchi.jp\0")
    (tmp_path / "Aoi4.dll").touch()
    monkeypatch.setattr(jp_compat, "find_host_jp_font", lambda: (tmp_path, "Noto"))
    assert jp_compat.needs_japanese_locale(exe, store)
    assert windows_deps.suggest(tmp_path, store, exe.name) == "Winetricks: mfc140, mfc42"
    (tmp_path / "winetricks.log").write_text("mfc140\n")
    assert windows_deps.suggest(tmp_path, store, exe.name, tmp_path) == "Winetricks: mfc42"


def test_mfc_imports_ignore_bundled_libraries_and_unrelated_drm(tmp_path):
    exe = tmp_path / "OtherDRM.exe"
    exe.write_bytes(b"MZ\0MFC42U.dll\0SoftDenchi\0")
    (tmp_path / "mfc42u.DLL").touch()
    assert not windows_deps.suggest(tmp_path, "dmm", exe.name)
    exe.write_bytes(b"MZ\0mfc140u.dll\0MFC42.dll\0")
    assert windows_deps.suggest(tmp_path, "gog", exe.name) == "Winetricks: mfc140, mfc42"


def test_dll_scan_ignores_local_components_and_existing_verb(tmp_path):
    exe = tmp_path / "Title.exe"
    exe.write_bytes(b"MZ\0MSVCP140.dll\0VCRUNTIME140_1.dll\0msvcr100.dll\0D3DX9_43.dll\0xaudio2_7.dll\0xBAD.dll\0")
    (tmp_path / "MSVCR100.DLL").touch()
    (tmp_path / "winetricks.log").write_text("vcrun2022\n")
    assert windows_deps.suggest(tmp_path, "gog", exe.name, tmp_path) == "Winetricks: d3dx9_43, xact"
    assert windows_deps.suggest(tmp_path, "gog", str(exe)) == "Winetricks: d3dx9_43, vcrun2022, xact"
    assert not windows_deps.suggest(tmp_path / "other", "gog", str(exe))


@pytest.mark.parametrize(("name", "config", "verb"), [
    ("Game.exe.config", '<supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.7.2" />', "dotnet48"),
    ("Game.exe.config", "<supportedRuntime version='v2.0.50727' />", "dotnet35sp1"),
    ("Game.runtimeconfig.json",
     '{"runtimeOptions":{"framework":{"name":"Microsoft.WindowsDesktop.App","version":"8.0.1"}}}',
     "dotnetdesktop8"),
    ("Game.runtimeconfig.json",
     '{"runtimeOptions":{"framework":{"name":"Microsoft.WindowsDesktop.App","version":"8;help"}}}', None),
])
def test_managed_runtime_is_selected_by_manifest(tmp_path, name, config, verb):
    (tmp_path / "Game.exe").write_bytes(b"MZ")
    (tmp_path / name).write_text(config)
    assert windows_deps.suggest(tmp_path, "itch", "Game.exe") == (f"Winetricks: {verb}" if verb else "")


def test_download_japanese_fonts_only_when_host_has_none(tmp_path, monkeypatch):
    (tmp_path / "Game.exe").write_bytes(b"MZ")
    (tmp_path / "data.xp3").touch()
    monkeypatch.setattr(jp_compat, "find_host_jp_font", lambda: None)
    assert windows_deps.suggest(tmp_path, "dlsite", "Game.exe") == "Winetricks: fakejapanese"
    monkeypatch.setattr(jp_compat, "find_host_jp_font", lambda: (tmp_path, "Noto"))
    assert not windows_deps.suggest(tmp_path, "dlsite", "Game.exe")


@pytest.mark.asyncio
async def test_auto_setup_requires_consent_and_uses_selected_plan(tmp_path, monkeypatch):
    from unifideck.launcher.proton.compat import winetricks
    from unifideck.launcher.proton.infrastructure import prefix_layout, umu_runtime

    (tmp_path / "Game.exe").write_bytes(b"MZ\0msvcp120.dll\0")
    monkeypatch.setattr(prefix_layout, "game_prefix_root", lambda _: tmp_path)
    plan = object()
    monkeypatch.setattr(rtp, "_plan", Mock(return_value=plan))
    command = Mock(return_value=(["umu", "winetricks", "vcrun2013"], {}, 1))
    monkeypatch.setattr(winetricks, "_command", command)
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(umu_runtime, "run_umu_with_retry", run)
    item = SimpleNamespace(store="jastusa", game_id="id", install_path=str(tmp_path), steam_app_id=7, proton_tool=None)
    events = []

    async def refresh(row):
        events.append(row.phase_message)
        if "license" in row.phase_message:
            assert not rtp.answer("jastusa:id", "Winetricks: dotnet48", True)
            assert rtp.answer("jastusa:id", "Winetricks: vcrun2013", len(events) > 1)

    await rtp.after_warmup(item, refresh, "Game.exe")
    command.assert_not_called()
    assert item.runtime_pending
    await rtp.after_warmup(item, refresh, "Game.exe")
    assert not item.runtime_pending
    assert events[-1] == "rtp-install:Winetricks: vcrun2013"
    command.assert_called_once_with(plan, ["vcrun2013"], tmp_path)
    run.assert_awaited_once()


@pytest.mark.asyncio
async def test_repair_rechecks_package_selection_and_stops_on_backup_failure(tmp_path, monkeypatch):
    from unifideck.launcher.proton.infrastructure import wineserver_reap
    from unifideck.rpc.mixins import runtime
    from unifideck.services.cloud_save import protect

    exe = tmp_path / "Game.exe"
    exe.write_bytes(b"MZ\0msvcp140.dll\0")
    rpc = runtime.RuntimeRPCMixin()
    rpc.sync_service = Mock()
    rpc.sync_service.get_game_info.return_value = {
        "store": "dlsite", "store_game_id": "RJ9876", "installed": True,
        "install_path": str(tmp_path), "exe_path": str(exe),
    }
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(wineserver_reap, "prefix_wine_pids", lambda _: [])
    monkeypatch.setattr(protect, "protect_saves", AsyncMock(side_effect=RuntimeError("Disk full")))
    install = AsyncMock()
    monkeypatch.setattr(rtp, "install", install)
    result = await rpc.repair_dependencies(3, "Winetricks: other")
    assert result == {"status": "license", "edition": "Winetricks: vcrun2022"}
    with pytest.raises(RuntimeError, match="Disk full"):
        await rpc.repair_dependencies(3, result["edition"])
    install.assert_not_awaited()
