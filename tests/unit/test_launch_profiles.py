from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from unifideck.launcher.proton import profiles
from unifideck.launcher.proton.infrastructure.game_exit import finish_game_run
from unifideck.launcher.types.errors import GameFailedError
from unifideck.rpc.mixins.launch import LaunchRPCMixin

KEY = "dlsite:RJ259845"


def plan(root):
    return SimpleNamespace(
        context=SimpleNamespace(store="dlsite", game_id="RJ259845", game_key=KEY),
        state=SimpleNamespace(proton_tool_id="GE-Proton10-34"),
        prefix_path=root, env={"PROTON_USE_WINED3D": "1", "SECRET": "private"},
    )


def test_only_clean_exit_updates_profile(tmp_path):
    (tmp_path / "winetricks.log").write_text("vcrun2022\nprivate\n")
    game = plan(tmp_path)
    finish_game_run(game, 0)
    game.state.proton_tool_id = "failed"
    with pytest.raises(GameFailedError):
        finish_game_run(game, 1)
    path = profiles.profile_path(KEY)
    assert "private" not in path.read_text()
    assert profiles.read_profile(path, KEY)["tool"] == "GE-Proton10-34"
    assert profiles.read_profile(path, KEY)["fixes"] == ["PROTON_USE_WINED3D", "vcrun2022"]
    assert profiles.read_profile(path, "jastusa:RJ259845") is None


@pytest.mark.asyncio
async def test_paired_profile_is_advisory_and_isolated_from_saves(tmp_path):
    client = Mock()
    client.is_active.return_value = True
    remote = {}

    async def push(store, identifier, folder):
        assert store == "unifideck-compat"
        remote[identifier] = (Path(folder) / "profile.json").read_bytes()

    async def pull(store, identifier, folder):
        (Path(folder) / "profile.json").write_bytes(remote[identifier])

    client.push_save, client.pull_save = push, pull
    game = plan(tmp_path)
    finish_game_run(game, 0)
    shared = await profiles.exchange(client, KEY, "share")
    game.state.proton_tool_id = "Local"
    finish_game_run(game, 0)
    assert await profiles.exchange(client, KEY, "peer") == shared
    assert profiles.read_profile(profiles.profile_path(KEY), KEY)["tool"] == "Local"
    remote[profiles.profile_id(KEY)] = b'{"game":"unrelated"}'
    assert await profiles.exchange(client, KEY, "peer") is None


@pytest.mark.asyncio
async def test_report_uses_latest_failure_without_contacting_peers():
    rpc = LaunchRPCMixin()
    rpc.services = Mock()
    client = rpc.services.cloudsave.iroh_client.return_value
    client.is_active.return_value = False
    rpc.services.launch_history.get_recent_failures.return_value = [
        {"error_code": "rc=8"}, {"error_code": "ProtonUnavailableError"},
    ]
    result = await rpc.launch_report(KEY)
    assert result["failure"]["error_code"] == "ProtonUnavailableError"
    assert not result["paired"]
    with pytest.raises(ValueError):
        await rpc.launch_report(KEY, "peer")
    client.pull_save.assert_not_called()


@pytest.mark.asyncio
async def test_raw_game_remembers_effective_launch_environment(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from unifideck.launcher.proton.handlers import generic
    from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan

    game = plan(tmp_path)
    game.context.exe_path = tmp_path / "Game.exe"
    game.state.game_args = []
    launch = ProtonLaunchPlan(game.context, game.state, tmp_path, tmp_path, tmp_path, {})
    monkeypatch.setattr(generic, "_prepare_raw_exe_launch", lambda _: None)
    monkeypatch.setattr(generic, "_raw_exe_env", lambda _: {"LANG": "ja_JP.UTF-8", "PROTON_USE_XALIA": "0"})
    monkeypatch.setattr(generic, "run_umu_with_retry", AsyncMock(return_value=0))
    await generic.generic_launch(launch)
    assert profiles.read_profile(profiles.profile_path(KEY), KEY)["fixes"] == ["Xalia off", "ja_JP"]
    assert not launch.env
