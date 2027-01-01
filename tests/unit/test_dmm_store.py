"""Unit tests for the FANZA / DMM store connector (Doujin, DLsoft, DGP v5)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import stat
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unifideck.auth.browser import OAuthBrowserMonitor
from unifideck.auth.browser_polling import _init_polling_state
from unifideck.core.types import AuthResult, Events
from unifideck.launcher.proton.handlers.dmm import (
    dmm_launch,
    parse_dgp_game_id,
    write_dgp_drm_token,
)
from unifideck.stores.dmm.auth import (
    SESSION_CAPTURE,
    WEB_LOGIN_URL,
    DmmAuthFlow,
    extract_dgp_callback_code,
    should_steer_to_library,
)
from unifideck.stores.dmm.dgp_api import (
    DgpAgreementRequiredError,
    DgpAuthError,
    DgpClientVersionError,
    DgpDeviceCheckError,
    DgpFileEntry,
    DgpFileList,
    DgpRegionError,
    DmmDgpApiClient,
    check_dgp_response,
    parse_cloudfront_signature,
)
from unifideck.stores.dmm.dgp_install import (
    _select_outdated_files,
    install_dgp_game,
    safe_dgp_file_path,
)
from unifideck.stores.dmm.install import DmmInstaller
from unifideck.stores.dmm.library import DmmLibraryReader
from unifideck.stores.dmm.session import (
    DmmSessionStore,
    filter_dmm_cookies,
    make_dgp_id,
    make_dlsoft_id,
    make_doujin_id,
    parse_dmm_game_id,
)
from unifideck.stores.dmm.store import DmmStore
from unifideck.stores.dmm.web_api import (
    DmmWebApiClient,
    DmmWebAuthError,
    DmmWebDownloadPlan,
    extract_csrf_token,
    large_dlsoft_package,
    large_doujin_cover,
    parse_jp_date,
    parse_size_text,
    volume_mb_to_bytes,
)


def _mock_bus() -> MagicMock:
    bus = MagicMock()
    bus.emit = AsyncMock()
    return bus


def test_game_id_codecs_roundtrip() -> None:
    assert make_doujin_id("d_12345") == "doujin_d_12345"
    assert make_dlsoft_id("apc_0001") == "dlsoft_apc_0001"
    assert make_dgp_id("gcl", "priconner") == "dgp_GCL_priconner"

    assert parse_dmm_game_id("doujin_d_12345") == ("doujin", "d_12345", "")
    assert parse_dmm_game_id("dlsoft_apc_0001") == ("dlsoft", "apc_0001", "")
    assert parse_dmm_game_id("dgp_ACL_foo_bar") == ("dgp", "foo_bar", "ACL")
    assert parse_dmm_game_id("dgp_AMAIN_xyz") == ("dgp", "xyz", "AMAIN")
    assert parse_dmm_game_id("weird_id") == ("unknown", "weird_id", "")


@pytest.mark.asyncio
async def test_session_store_filters_junk_and_persists_0600(tmp_path: Path) -> None:
    sess_file = tmp_path / "dmm_session.json"
    store = DmmSessionStore(str(sess_file))
    junk_name = "a" * 40
    raw = [
        {"name": "login_secure_id", "value": "sec123", "domain": ".dmm.co.jp", "path": "/"},
        {"name": "__cf_bm", "value": "noise", "domain": ".dmm.co.jp", "path": "/"},
        {"name": junk_name, "value": "x" * 250, "domain": "www.dmm.co.jp", "path": "/dc"},
        {"name": "other", "value": "skip", "domain": "example.com", "path": "/"},
    ]
    kept = filter_dmm_cookies(raw)
    assert [c["name"] for c in kept] == ["login_secure_id"]

    sample_val = "tok_" + "abc"
    store.save(cookies=raw, dgp_access_token=sample_val)
    assert sess_file.exists()
    mode = stat.S_IMODE(sess_file.stat().st_mode)
    assert mode == 0o600

    reloaded = DmmSessionStore(str(sess_file))
    assert reloaded.has_web_session() is True
    assert reloaded.has_dgp_session() is True
    assert reloaded.dgp_access_token == sample_val
    dev1 = reloaded.ensure_device_identity()
    dev2 = reloaded.ensure_device_identity()
    assert dev1 == dev2
    assert dev1["user_os"] == "win"

    jar = reloaded.build_cookie_jar()
    names = {m.key for m in jar}
    assert "login_secure_id" in names
    assert "age_check_done" in names

    reloaded.clear()
    assert not sess_file.exists()
    assert not reloaded.has_session()


def test_web_parsers() -> None:
    assert parse_size_text("2.5GB") == round(2.5 * 1024**3)
    assert parse_size_text("512 KB") == 512 * 1024
    assert parse_size_text("invalid") is None
    assert volume_mb_to_bytes("100.5") == round(100.5 * 1024 * 1024)
    assert volume_mb_to_bytes(None) is None
    assert parse_jp_date("2026年8月9日") == "2026-08-09"
    assert large_doujin_cover("//doujin-assets.dmm.co.jp/d_100pl-100x75.jpg") == (
        "https://doujin-assets.dmm.co.jp/d_100pl.jpg"
    )
    assert large_dlsoft_package("https://pics.dmm.co.jp/mono/game/foo_01ps.jpg") == (
        "https://pics.dmm.co.jp/mono/game/foo_01pl.jpg"
    )
    assert (
        extract_csrf_token('<meta name="csrf-token" content="abcDEF123">') == "abcDEF123"
    )


def test_dgp_error_classification_and_cloudfront_signature() -> None:
    assert check_dgp_response({"result_code": 100, "data": {}})["result_code"] == 100
    with pytest.raises(DgpAuthError):
        check_dgp_response({"result_code": 203, "error": "login required"})
    with pytest.raises(DgpDeviceCheckError):
        check_dgp_response({"result_code": 307, "error": "device check"})
    with pytest.raises(DgpAgreementRequiredError):
        check_dgp_response({"result_code": 308, "error": "agreement"})
    with pytest.raises(DgpRegionError):
        check_dgp_response({"result_code": 801, "error": "country not allowed"})
    with pytest.raises(DgpClientVersionError):
        check_dgp_response({"result_code": 912, "error": "old client"})

    sig = parse_cloudfront_signature(
        "CloudFront-Policy=pol; CloudFront-Signature=sig; CloudFront-Key-Pair-Id=kid",
    )
    assert sig == {"Policy": "pol", "Signature": "sig", "Key-Pair-Id": "kid"}


def test_auth_url_helpers() -> None:
    assert (
        extract_dgp_callback_code(
            "https://webdgp-gameplayer.games.dmm.com/login/success?code=XYZ_99",
        )
        == "XYZ_99"
    )
    assert extract_dgp_callback_code("https://www.dmm.co.jp/dc/-/mylibrary/") is None
    assert should_steer_to_library("https://www.dmm.co.jp/top/") is True
    assert should_steer_to_library("https://accounts.dmm.co.jp/service/login/password") is False
    assert should_steer_to_library("https://www.dmm.co.jp/dc/-/mylibrary/") is False


@pytest.mark.asyncio
async def test_dgp_redirect_waits_for_fanza_cookies() -> None:
    monitor = OAuthBrowserMonitor(MagicMock())
    callback = {"type": "page", "url": "https://webdgp-gameplayer.games.dmm.com/login/success?code=demo"}
    start = asyncio.get_running_loop().time()
    state = _init_polling_state()
    assert await monitor._capture_from_targets([callback], [], state, start, SESSION_CAPTURE) is None

    library = {"type": "page", "url": "https://www.dmm.co.jp/dc/-/mylibrary/"}
    with patch("unifideck.auth.browser_content.extract_code_from_page", AsyncMock(return_value="[]")):
        result = await monitor._capture_from_targets([callback, library], [], state, start, SESSION_CAPTURE)
    assert result and result.code == "[]"

    # Ordinary OAuth sign-ins still accept intermediate URL codes.
    oauth = await monitor._capture_from_targets([callback], [], _init_polling_state(), start, None)
    assert oauth and oauth.code == "demo"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["blocked", "region", "closed", "web-only"])
async def test_dmm_web_unavailable_after_login(tmp_path: Path, mode: str) -> None:
    bus, orch, edge, dgp = _mock_bus(), MagicMock(), MagicMock(), MagicMock()
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    flow = DmmAuthFlow(bus, orch, sessions, MagicMock(), dgp, lambda: edge)
    callback = [{"type": "page", "url": "https://webdgp-gameplayer.games.dmm.com/login/success?code=demo"}]
    blocked = [{"type": "page", "url": "https://support.fanza.jp/accounts/article/45804"}]
    if mode == "region":
        blocked = [{"type": "page", "url": "https://special.fanza.jp/not-available-in-your-region/?source=login"}]
    dgp.exchange_code = AsyncMock(return_value="fixture")
    edge.navigate_tab = AsyncMock(return_value=True)
    pages = [] if mode == "web-only" else [callback]
    sequence = pages + ([[], [], []] if mode == "closed" else [blocked])
    edge.list_targets.side_effect = (
        lambda: sequence.pop(0) if len(sequence) > 1 else sequence[0]
    )
    with (
        patch("unifideck.stores.dmm.auth._STEER_POLL_S", 0),
        patch("unifideck.stores.dmm.auth.serve_callback_locally", new_callable=AsyncMock) as guard,
    ):
        await asyncio.wait_for(flow._steer_loop(), timeout=2)
    guard.assert_awaited_once_with(edge.cdp_port, "https://webdgp-gameplayer.games.dmm.com/login/success")
    orch.cancel_background.assert_called_once()
    if mode == "web-only":
        bus.emit.assert_awaited_once_with(Events.STORE_AUTH_FAILED, store="dmm", error="region_unavailable")
    else:
        assert sessions.has_dgp_session() and not sessions.has_web_session()
        bus.emit.assert_any_await(Events.STORE_AUTH_COMPLETE, store="dmm")
        assert bus.emit.await_count == (2 if mode in ("blocked", "region") else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("web", ["missing", "expired", "valid"])
async def test_dmm_token_does_not_skip_missing_web_login(tmp_path: Path, web: str) -> None:
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    saved = "fixture"
    sessions.save(dgp_access_token=saved)
    if web != "missing":
        sessions.save(cookies=[{"name": "login_secure_id", "domain": ".dmm.co.jp", "value": "fixture"}])
    bus, orch, api, dgp = _mock_bus(), MagicMock(), AsyncMock(), AsyncMock()
    api.validate_session.return_value = web == "valid"
    dgp.validate_token.return_value = True
    flow = DmmAuthFlow(bus, orch, sessions, api, dgp, lambda: None)

    async def launch(**kwargs: Any) -> AuthResult:
        return AuthResult(success=True, url=await kwargs["get_url"](), metadata={"pending": True})

    orch.run_flow = AsyncMock(side_effect=launch)
    with patch.object(flow, "_start_steering") as steer:
        result = await flow.start_auth()
    if web == "valid":
        orch.run_flow.assert_not_awaited()
        bus.emit.assert_awaited_once_with(Events.STORE_AUTH_COMPLETE, store="dmm")
    else:
        assert result.url == "https://www.dmm.co.jp/dc/-/mylibrary/"
        steer.assert_called_once_with(resume_web=True)
        bus.emit.assert_not_awaited()
    dgp.get_login_url.assert_not_awaited()
    assert sessions.dgp_access_token == saved


@pytest.mark.asyncio
async def test_auth_flow_fallback_and_cookie_exchange(tmp_path: Path) -> None:
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    web_api = DmmWebApiClient(sessions)
    dgp_api = DmmDgpApiClient(sessions)
    orch = MagicMock()
    orch.is_running = False
    flow = DmmAuthFlow(
        bus=_mock_bus(),
        orchestrator=orch,
        session_store=sessions,
        web_api=web_api,
        dgp_api=dgp_api,
        edge=lambda: None,
    )

    with patch.object(dgp_api, "get_login_url", AsyncMock(side_effect=DgpRegionError(801))):
        url = await flow._resolve_start_url()
    assert url == WEB_LOGIN_URL

    expected_dgp = "dgp_" + "tok_1"
    with patch.object(dgp_api, "exchange_code", AsyncMock(return_value=expected_dgp)):
        ok = await flow._handle_dgp_callback("code123")
    assert ok is True
    assert sessions.dgp_access_token == expected_dgp

    cookies_json = json.dumps([
        {"name": "login_secure_id", "value": "sec", "domain": ".dmm.co.jp", "path": "/"},
    ])
    with patch.object(web_api, "validate_session", AsyncMock(return_value=True)):
        res = await flow._exchange_cookies(cookies_json)
    assert res.success is True
    assert sessions.has_web_session() is True
    assert sessions.has_dgp_session() is True


@pytest.mark.asyncio
async def test_library_reader_merges_all_three_floors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    dgp_val = "dgp_" + "tok"
    sessions.save(
        cookies=[{"name": "login_secure_id", "value": "sec", "domain": ".dmm.co.jp", "path": "/"}],
        dgp_access_token=dgp_val,
    )
    web_api = DmmWebApiClient(sessions)
    dgp_api = DmmDgpApiClient(sessions)
    reader = DmmLibraryReader(
        sessions=sessions,
        web_api=web_api,
        dgp_api=dgp_api,
        installed_loader=dict,
    )

    doujin_items = [
        {
            "contentId": "d_111",
            "productId": "d_111",
            "title": "Doujin RPG",
            "imageSrc": "https://img.dmm.co.jp/d_111pl-100x75.jpg",
            "makerName": "CircleA",
            "isDownloadGame": True,
            "_purchased_at": "2026-01-01",
        },
    ]
    dlsoft_items = [
        {
            "productId": "apc_222",
            "contentId": "apc_222",
            "title": "DLsoft VN",
            "packageImageUrl": "https://pics.dmm.co.jp/apc_222ps.jpg",
            "brand": {"name": "BrandB"},
            "deliveryBeginDate": "2025-12-01",
            "_volume": "512",
        },
    ]
    dgp_items = [
        {
            "product_id": "priconner",
            "type": "GCL",
            "title": "Princess Connect",
            "package_image_url": "https://cdn.dmm.com/priconne.jpg",
            "is_game_requires_install": True,
        },
    ]

    with (
        patch.object(web_api, "get_doujin_games", AsyncMock(return_value=doujin_items)),
        patch.object(web_api, "get_dlsoft_games", AsyncMock(return_value=dlsoft_items)),
        patch.object(dgp_api, "get_my_games", AsyncMock(return_value=dgp_items)),
    ):
        games = await reader.get_library()

    by_id = {g.store_game_id: g for g in games}
    assert set(by_id) == {"doujin_d_111", "dlsoft_apc_222", "dgp_GCL_priconner"}
    assert by_id["doujin_d_111"].hero_url == "https://img.dmm.co.jp/d_111pl.jpg"
    assert by_id["dlsoft_apc_222"].hero_url == "https://pics.dmm.co.jp/apc_222pl.jpg"
    assert by_id["dlsoft_apc_222"].size_bytes == 512 * 1024 * 1024
    assert by_id["dgp_GCL_priconner"].metadata["game_type"] == "GCL"


@pytest.mark.asyncio
async def test_library_reader_isolates_partial_auth_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    expired_val = "expired_" + "tok"
    sessions.save(
        cookies=[{"name": "login_secure_id", "value": "sec", "domain": ".dmm.co.jp", "path": "/"}],
        dgp_access_token=expired_val,
    )
    web_api = DmmWebApiClient(sessions)
    dgp_api = DmmDgpApiClient(sessions)
    reader = DmmLibraryReader(
        sessions=sessions, web_api=web_api, dgp_api=dgp_api, installed_loader=dict,
    )

    with (
        patch.object(
            web_api,
            "get_doujin_games",
            AsyncMock(return_value=[{"contentId": "d_1", "title": "Game 1", "isDownloadGame": True}]),
        ),
        patch.object(web_api, "get_dlsoft_games", AsyncMock(return_value=[])),
        patch.object(dgp_api, "get_my_games", AsyncMock(side_effect=DgpAuthError(203, "expired"))),
    ):
        games = await reader.get_library()
    assert [g.store_game_id for g in games] == ["doujin_d_1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("game_id", "target"), [
    ("doujin_d_999", "Game.exe"),
    ("doujin_d_999", "disc/ゲーム/maid01.exe"),
    ("dlsoft_ahsarch_0022", "BUNNYBLACK/16bunnyDRM_V111/bunny/BunnyDRM.exe"),
])
async def test_web_archive_local_zip_install_and_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, game_id: str, target: str,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    local_zip = tmp_path / "game.zip"
    with zipfile.ZipFile(local_zip, "w") as zf:
        zf.writestr(target, b"MZ" + b"\x00" * 128)
        if target.startswith("disc/"):
            zf.writestr("disc/autorun.inf", "[Autorun]\nopen=startup.exe")
            for name in ("startup.exe", "install.exe", "SupportTools.exe"):
                zf.writestr("disc/" + name, b"MZ" + bytes(256))
            zf.writestr("disc/ゲーム/data.xp3", b"data")

        if game_id.startswith("dlsoft_"):
            root = Path(target).parent.parent
            for name in ("InstLnch.exe", "install.exe"):
                zf.writestr(str(root / name), b"MZ" + bytes(256))
            zf.writestr(str(root / "bunny/unit.vfs"), b"data")

    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    installer = DmmInstaller(
        web_api=DmmWebApiClient(sessions),
        dgp_api=DmmDgpApiClient(sessions),
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=lambda gid: {"title": "Test Doujin", "size_bytes": 130},
    )

    result = await installer.install_game(
        game_id,
        install_path=str(tmp_path / "Games"),
        local_archive=str(local_zip),
    )
    assert result.success is True
    assert result.install_path
    assert Path(result.metadata["exe_path"]) == Path(result.install_path) / target

    verified = installer._markers.verify(game_id, result.metadata["exe_path"])
    assert verified is not None
    assert verified[2] is False

    if game_id.startswith("dlsoft_"):
        # A pre-fix installation has a valid PE file in both records, but
        # it opens setup. Verify must repair that without a second download.
        marker = installer._markers.load(game_id)
        assert marker is not None
        menu = str(Path(result.install_path) / Path(target).parent.parent / "InstLnch.exe")
        installer._markers.save(game_id, {**marker, "exe_path": menu})
        repaired = installer._markers.verify(game_id, menu)
        assert repaired == (result.install_path, result.metadata["exe_path"], True)

    uninstall = await installer.uninstall_game(game_id)
    assert uninstall.success is True
    assert not await asyncio.to_thread(os.path.exists, result.install_path)


def test_dgp_file_path_rejects_traversal_and_selects_outdated(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="Unsafe DGP file path"):
        safe_dgp_file_path(tmp_path, "/../escape.exe")

    ok_file = tmp_path / "data.bin"
    payload = b"hello-dgp"
    ok_file.write_bytes(payload)
    md5 = hashlib.md5(payload).hexdigest()  # noqa: S324

    stale_file = tmp_path / "old.tmp"
    stale_file.write_bytes(b"remove-me")

    entries = (
        DgpFileEntry("/data.bin", "p/data.bin", len(payload), md5, 1700000000000, True, False),
        DgpFileEntry("/game.exe", "p/game.exe", 10, "deadbeef", 1700000000000, True, False),
        DgpFileEntry("/old.tmp", "p/old.tmp", 9, "", 0, False, True),
    )
    outdated, already_ok = _select_outdated_files(tmp_path, entries)
    assert [e.local_path for e in outdated] == ["/game.exe"]
    assert already_ok == len(payload)
    assert not stale_file.exists()


@pytest.mark.asyncio
async def test_dgp_install_confirms_agreement_and_tracks_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    live_val = "tok_" + "live"
    sessions.save(dgp_access_token=live_val)
    dgp_api = DmmDgpApiClient(sessions)

    manifest = {
        "install_dir": "SampleDgp",
        "file_list_url": "/v5/filelist/sample",
        "sign": "CloudFront-Policy=p; CloudFront-Signature=s; CloudFront-Key-Pair-Id=k",
        "latest_version": "1.2.0",
        "total_size": 10,
    }
    exe_bytes = b"MZ12345678"
    file_list = DgpFileList(
        domain="https://cdn.example.com",
        signature_params={"Policy": "p", "Signature": "s", "Key-Pair-Id": "k"},
        files=(
            DgpFileEntry(
                "/Game.exe",
                "files/Game.exe",
                len(exe_bytes),
                hashlib.md5(exe_bytes).hexdigest(),  # noqa: S324
                1700000000000,
                True,
                False,
            ),
        ),
    )

    install_calls = 0

    async def _fake_install_info(pid: str, gtype: str) -> dict[str, Any]:
        nonlocal install_calls
        install_calls += 1
        if install_calls == 1:
            raise DgpAgreementRequiredError(308, "agreement required")
        return manifest

    async def _fake_download_all(
        api: Any, fl: DgpFileList, outdated: list[DgpFileEntry], game_dir: Path, **kw: Any,
    ) -> None:
        del api, fl, kw
        for entry in outdated:
            target = safe_dgp_file_path(game_dir, entry.local_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(exe_bytes)

    with (
        patch.object(dgp_api, "get_install_info", side_effect=_fake_install_info),
        patch.object(dgp_api, "confirm_agreement", AsyncMock()) as confirm_mock,
        patch.object(dgp_api, "fetch_file_list", AsyncMock(return_value=file_list)),
        patch.object(
            dgp_api,
            "get_launch_info",
            AsyncMock(return_value={"exec_file_name": "Game.exe", "latest_version": "1.2.0"}),
        ),
        patch("unifideck.stores.dmm.dgp_install._download_all_files", side_effect=_fake_download_all),
    ):
        outcome = await install_dgp_game(
            dgp_api,
            game_id="dgp_GCL_sample",
            product_id="sample",
            game_type="GCL",
            title="Sample DGP",
            target_root=tmp_path / "Games",
        )

    assert confirm_mock.await_count == 1
    assert outcome.latest_version == "1.2.0"
    assert outcome.exec_file_name == "Game.exe"
    assert (outcome.game_dir / "Game.exe").read_bytes() == exe_bytes

    # Verify store.check_for_updates detects version bump
    store = DmmStore(bus=_mock_bus(), cache=MagicMock())
    store._sessions = sessions
    store._dgp_api = dgp_api
    store._installer._markers.save(
        "dgp_GCL_sample",
        {
            "title": "Sample DGP",
            "floor": "dgp",
            "install_path": str(outcome.game_dir),
            "exe_path": str(outcome.game_dir / "Game.exe"),
            "installed_revision": "1.2.0",
        },
    )
    with patch.object(
        dgp_api,
        "get_launch_info",
        AsyncMock(return_value={"latest_version": "1.3.0"}),
    ):
        updatable = await store.check_for_updates()
    assert updatable == ["dgp_GCL_sample"]


@pytest.mark.asyncio
async def test_proton_dmm_launcher_handles_dgp_tokens_and_archive_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert parse_dgp_game_id("dgp_GCL_priconner") == ("GCL", "priconner")
    assert parse_dgp_game_id("doujin_d_123") is None

    # Write DMM session file with DGP token
    sess_path = tmp_path / ".local" / "share" / "unifideck" / "dmm_session.json"
    sess_path.parent.mkdir(parents=True, exist_ok=True)
    sess_path.write_text(
        json.dumps({
            "dgp_access_token": "tok_live",
            "device": {"mac_address": "00:11:22:33:44:55", "hdd_serial": "a", "motherboard": "b"},
        }),
        encoding="utf-8",
    )

    game_dir = tmp_path / "game"
    game_dir.mkdir()
    exe_file = game_dir / "App.exe"
    exe_file.write_bytes(b"MZ")
    prefix = tmp_path / "pfx"
    prefix.mkdir()

    ctx = MagicMock()
    ctx.store = "dmm"
    ctx.game_id = "dgp_GCL_priconner"
    ctx.game_key = "dmm:dgp_GCL_priconner"
    ctx.exe_path = exe_file
    ctx.work_dir = game_dir
    ctx.env_overrides = {}

    plan = MagicMock()
    plan.context = ctx
    plan.prefix_path = prefix
    plan.env = {}
    plan.python_bin = Path("/usr/bin/python3")
    plan.umu_wrapper = Path("/usr/bin/umu-run")
    plan.state = MagicMock(game_args=["--extra"])
    plan.on_process_start = None

    launch_resp = {
        "result_code": 100,
        "data": {
            "exec_file_name": "App.exe",
            "execute_args": "/viewer_id=42 /onetime_token=secret99",
            "drm_auth_token": "drm_payload_xyz",
        },
    }

    captured_argv: list[str] = []

    async def _fake_umu(argv: list[str], **kw: Any) -> int:
        del kw
        captured_argv.extend(argv)
        return 0

    with (
        patch(
            "unifideck.launcher.proton.handlers.dmm._request_dgp_launch_sync",
            return_value=launch_resp,
        ),
        patch("unifideck.launcher.proton.handlers.dmm.run_umu_with_retry", side_effect=_fake_umu),
        patch("unifideck.launcher.proton.handlers.dmm.finish_game_run", side_effect=lambda p, rc: rc),
        patch("unifideck.launcher.proton.handlers.dmm._prepare_raw_exe_launch"),
        patch("unifideck.launcher.proton.handlers.dmm.replace", side_effect=lambda p, **kw: p),
    ):
        rc = await dmm_launch(plan)

    assert rc == 0
    assert "/viewer_id=42" in captured_argv
    assert "/onetime_token=secret99" in captured_argv
    assert "--extra" in captured_argv

    b64_name = base64.b64encode(b"priconner").decode("ascii")
    drm_file = prefix / "drive_c" / "users" / "steamuser" / ".DMMGamePlayer" / b64_name
    assert drm_file.read_text(encoding="utf-8") == "drm_payload_xyz"

    # Non-DGP (Doujin) delegates straight to _raw_exe_launch
    ctx.game_id = "doujin_d_123"
    with patch(
        "unifideck.launcher.proton.handlers.dmm._raw_exe_launch",
        AsyncMock(return_value=0),
    ) as raw_mock:
        rc2 = await dmm_launch(plan)
    assert rc2 == 0
    assert raw_mock.await_count == 1


def test_write_dgp_drm_token_empty_is_noop(tmp_path: Path) -> None:
    assert write_dgp_drm_token(tmp_path, "abc", "") is None


@pytest.mark.asyncio
async def test_web_api_session_revive_on_401(tmp_path: Path) -> None:
    sessions = DmmSessionStore(str(tmp_path / "dmm_session.json"))
    sessions.save(
        cookies=[{"name": "login_secure_id", "value": "sec", "domain": ".dmm.co.jp", "path": "/"}],
    )
    api = DmmWebApiClient(sessions)

    with (
        patch.object(api, "revive_session", AsyncMock(return_value=True)) as revive_mock,
        patch.object(
            api,
            "_fetch_json",
            AsyncMock(return_value={"error_code": 0, "data": {"items": {}}}),
        ),
    ):
        assert await api.validate_session() is True
        assert revive_mock.await_count == 0

    with patch.object(api, "_fetch_json", AsyncMock(side_effect=DmmWebAuthError("expired"))):
        assert await api.validate_session() is False


def test_download_plan_defaults() -> None:
    plan = DmmWebDownloadPlan(game_id="doujin_d_1", urls=("https://www.dmm.co.jp/dl/1",))
    assert plan.has_softdenchi is False
    assert plan.warnings == ()


def test_dmm_store_info_and_config_defaults(tmp_path: Path) -> None:
    store = DmmStore(bus=_mock_bus(), cache=MagicMock())
    assert store.store_info.name == "dmm"
    assert store.store_info.display_name == "FANZA / DMM"
    assert store.store_info.auth_method == "oauth_cli"
    assert store.store_info.supports_install is True
    assert os.path.basename(str(store._installer._markers.marker_dir())) == "dmm_installed"
