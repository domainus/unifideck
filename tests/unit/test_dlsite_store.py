"""Unit tests for the DLsite store connector (API, auth, library, installer)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.core.types import Events
from unifideck.stores.dlsite.api import (
    DlsiteApiClient,
    DlsiteAuthError,
    DlsiteDownloadPlan,
    DlsiteSerialNumber,
    DlsiteSessionStore,
    classify_download_redirect,
    filter_cdp_cookies,
    normalize_dlsite_url,
    parse_customer_id,
    parse_serial_download_url,
    parse_serial_numbers,
    parse_split_download_urls,
    pick_work_title,
)
from unifideck.stores.dlsite.auth import DlsiteAuthFlow, should_steer_to_play
from unifideck.stores.dlsite.install import DlsiteInstaller
from unifideck.stores.dlsite.library import DlsiteLibraryReader
from unifideck.stores.dlsite.store import DlsiteStore
from unifideck.stores.shared.archive_extract import (
    _is_nsis_installer,
    _is_split_volume_set,
    ascii_dir_name,
    detect_format,
    extract_archive,
    unpack_or_stage,
)

# ── Pure helpers ──────────────────────────────────────────────────────────


def test_normalize_dlsite_url_handles_scheme_relative() -> None:
    assert (
        normalize_dlsite_url("//img.dlsite.jp/modpub/RJ001.jpg")
        == "https://img.dlsite.jp/modpub/RJ001.jpg"
    )
    assert normalize_dlsite_url("https://img.dlsite.jp/a.jpg") == "https://img.dlsite.jp/a.jpg"
    assert normalize_dlsite_url(None) == ""


def test_pick_work_title_prefers_en_then_ja() -> None:
    assert pick_work_title({"ja_JP": "作品", "en_US": "English Title"}, "RJ1") == "English Title"
    assert pick_work_title({"ja_JP": "日本語タイトル"}, "RJ2") == "日本語タイトル"
    assert pick_work_title({}, "RJ3") == "RJ3"


def test_parse_customer_id_validates_non_empty_nonzero() -> None:
    assert parse_customer_id({"customer_id": "12345"}) == "12345"
    assert parse_customer_id({"customer_id": 99}) == "99"
    assert parse_customer_id([]) is None
    assert parse_customer_id({}) is None
    assert parse_customer_id({"customer_id": 0}) is None
    assert parse_customer_id({"customer_id": "0"}) is None


def test_filter_cdp_cookies_drops_cloudflare_and_foreign_hosts() -> None:
    raw = [
        {"name": "__DLsite_SID", "value": "abc", "domain": ".dlsite.com", "path": "/"},
        {"name": "play_session", "value": "xyz", "domain": "play.dlsite.com", "path": "/"},
        {"name": "cf_clearance", "value": "1", "domain": ".dlsite.com", "path": "/"},
        {"name": "__cf_bm", "value": "2", "domain": ".dlsite.com", "path": "/"},
        {"name": "other", "value": "3", "domain": "evil.example", "path": "/"},
    ]
    kept = filter_cdp_cookies(raw)
    assert [c["name"] for c in kept] == ["__DLsite_SID", "play_session"]


def test_classify_download_redirect() -> None:
    assert (
        classify_download_redirect(
            "https://www.dlsite.com/home/download/=/product_id/RJ123456.html"
        )
        == "direct"
    )
    assert (
        classify_download_redirect(
            "https://www.dlsite.com/home/download/split/=/product_id/RJ123456.html"
        )
        == "split"
    )
    assert (
        classify_download_redirect(
            "https://www.dlsite.com/home/serial/=/product_id/VJ123456.html"
        )
        == "serial"
    )
    assert classify_download_redirect("/restricted-access-notice") == "restricted"
    assert classify_download_redirect("/home/login") == "login"
    assert classify_download_redirect("https://example.com/other") == "unknown"


def test_parse_split_and_serial_html() -> None:
    split_body = """
        <a href="https://www.dlsite.com/home/download/=/number/2/product_id/RJ123456.html">2</a>
        <a href="https://www.dlsite.com/home/download/=/number/1/product_id/RJ123456.html">1</a>
        <a href="/home/download/split/=/product_id/RJ123456.html">self</a>
    """
    urls = parse_split_download_urls(
        "https://www.dlsite.com/home/download/split/=/product_id/RJ123456.html",
        split_body,
    )
    assert urls == [
        "https://www.dlsite.com/home/download/=/number/1/product_id/RJ123456.html",
        "https://www.dlsite.com/home/download/=/number/2/product_id/RJ123456.html",
    ]

    serial_body = """
        <a href="https://www.dlsite.com/home/download/=/product_id/VJ123456.html">DL</a>
        <h2>シリアル番号</h2>
        <table><tr><th>シリアル番号</th><td><strong>ABCD-1234-EFGH</strong></td></tr></table>
    """
    dl_url = parse_serial_download_url(
        "https://www.dlsite.com/home/serial/=/product_id/VJ123456.html",
        serial_body,
    )
    assert dl_url == "https://www.dlsite.com/home/download/=/product_id/VJ123456.html"
    assert parse_serial_numbers(serial_body) == [
        DlsiteSerialNumber(label="シリアル番号", value="ABCD-1234-EFGH"),
    ]


def test_parse_playdrm_serial_page_skips_icons_and_reads_license_key() -> None:
    body = """
        <link rel="apple-touch-icon"
              href="https://www.dlsite.com/modpub/images/web/common/apple_touch_icon_57x57.png">
        <link rel="shortcut icon" href="/images/web/common/favicon.ico">
        <h2>ライセンスキー</h2>
        <table>
          <tr>
            <th>ライセンスキー</th>
            <td><strong class="color_02">ABCD-1234-EFGH</strong></td>
          </tr>
        </table>
        <h2>ファイルダウンロード</h2>
        <p class="work_download">
          <a href="https://www.dlsite.com/home/download/=/product_id/VJ004564.html">DL</a>
        </p>
    """

    assert parse_serial_download_url(
        "https://www.dlsite.com/home/serial/=/product_id/VJ004564.html",
        body,
    ) == "https://www.dlsite.com/home/download/=/product_id/VJ004564.html"
    assert parse_serial_numbers(body) == [
        DlsiteSerialNumber(label="ライセンスキー", value="ABCD-1234-EFGH"),
    ]


def test_should_steer_to_play() -> None:
    assert should_steer_to_play("https://www.dlsite.com/home/") is True
    assert should_steer_to_play("https://www.dlsite.com/home/mypage") is True
    assert should_steer_to_play("https://www.dlsite.com/eng/mypage") is True
    assert should_steer_to_play("https://www.dlsite.com/maniax/mypage") is True
    assert should_steer_to_play("https://www.dlsite.com/home/login/=/skip_register/1") is False
    assert should_steer_to_play("https://www.dlsite.com/eng/login/=/skip_register/1") is False
    assert should_steer_to_play("https://www.dlsite.com/maniax/login/") is False
    assert should_steer_to_play("https://www.dlsite.com/home/regist/user") is False
    assert should_steer_to_play("https://login.dlsite.com/login") is False
    assert should_steer_to_play("https://play.dlsite.com/") is False


@pytest.mark.asyncio
async def test_steer_auth_tab_retries_failed_navigate_and_stops_when_inactive() -> None:
    from unifideck.stores.shared.browser_auth_rebuild import steer_auth_tab

    attempts: list[str] = []
    outcomes = [False, True]
    active = True

    class _Edge:
        def list_targets(self) -> list[dict[str, Any]]:
            return [
                {"type": "page", "url": "about:blank"},
                {"type": "page", "url": "https://www.dlsite.com/home/mypage"},
            ]

        async def navigate_tab(self, url: str) -> bool:
            nonlocal active
            attempts.append(url)
            ok = outcomes.pop(0) if outcomes else True
            if ok:
                active = False
            return ok

    await steer_auth_tab(
        _Edge,
        should_steer_to_play,
        "https://play.dlsite.com/",
        log_prefix="[dlsite]",
        poll_seconds=0.01,
        max_steers=3,
        deadline_seconds=2.0,
        is_active=lambda: active,
    )
    assert attempts == ["https://play.dlsite.com/", "https://play.dlsite.com/"]


def test_detect_format_recognizes_rar_sfx_stub(tmp_path: Path) -> None:
    sfx = tmp_path / "RJ123456.part1.exe"
    sfx.write_bytes(b"MZ" + b"\x00" * 1024 + b"Rar!\x1a\x07\x01\x00" + b"\x00" * 64)
    assert detect_format(sfx) == "rar"


def test_ascii_dir_name_strips_japanese_brackets_and_falls_back_to_work_id() -> None:
    assert ascii_dir_name("【English.ver】King Exit", "RJ01554607") == "English.ver King Exit (RJ01554607)"
    assert ascii_dir_name("もんむす・くえすと! ぱらどっくすRPG終章", "RJ01114724") == "RPG (RJ01114724)"
    assert ascii_dir_name("日本語タイトル", "RJ999") == "RJ999"


@pytest.mark.asyncio
async def test_extract_archive_decodes_cp932_zip_entries(tmp_path: Path) -> None:
    archive = tmp_path / "jp.zip"
    # Build a genuine legacy Windows zip where filename bytes are raw CP932
    # with UTF-8 flag bit (0x800) cleared.
    cp932_bytes = "説明書.txt".encode("cp932")
    placeholder = b"X" * len(cp932_bytes)
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(placeholder.decode("ascii"), b"hello")
    raw = archive.read_bytes().replace(placeholder, cp932_bytes)
    archive.write_bytes(raw)

    out_dir = tmp_path / "out"
    await extract_archive(archive, out_dir, fallback_zip_encoding="cp932")
    assert (out_dir / "説明書.txt").is_file()


# ── Session persistence & Auth exchange ──────────────────────────────────


@pytest.mark.asyncio
async def test_session_store_save_and_clear(tmp_path: Path) -> None:
    session_file = tmp_path / "dlsite_session.json"
    store = DlsiteSessionStore(str(session_file))
    assert store.has_session() is False

    store.save(
        [{"name": "__DLsite_SID", "value": "secret", "domain": ".dlsite.com", "path": "/"}],
        customer_id="cust-42",
    )
    assert session_file.exists()
    assert (session_file.stat().st_mode & 0o777) == 0o600

    reloaded = DlsiteSessionStore(str(session_file))
    assert reloaded.has_session() is True
    assert reloaded.customer_id == "cust-42"

    reloaded.clear()
    assert reloaded.has_session() is False
    assert not session_file.exists()


@pytest.mark.asyncio
async def test_dlsite_auth_exchange_validates_and_persists(tmp_path: Path) -> None:
    sessions = DlsiteSessionStore(str(tmp_path / "session.json"))
    api = MagicMock(spec=DlsiteApiClient)
    api.validate_session = AsyncMock(return_value="cust-99")
    bus = MagicMock()
    bus.emit = AsyncMock()
    orch = MagicMock()
    orch.cancel_background = MagicMock()

    flow = DlsiteAuthFlow(bus, orch, sessions, api, edge=lambda: None)
    payload = json.dumps([
        {"name": "__DLsite_SID", "value": "tok", "domain": ".dlsite.com", "path": "/"},
        {"name": "cf_clearance", "value": "drop", "domain": ".dlsite.com", "path": "/"},
    ])
    res = await flow._exchange_cookies(payload)
    assert res.success is True
    assert sessions.customer_id == "cust-99"
    assert len(sessions.cookies) == 1


# ── Library filtering & Install pipeline ─────────────────────────────────


@pytest.mark.asyncio
async def test_dlsite_library_filters_non_game_works(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    api = MagicMock(spec=DlsiteApiClient)
    api.get_content_count = AsyncMock(return_value={"user": 3, "page_limit": 100})
    api.get_sales = AsyncMock(
        return_value=[
            {"workno": "RJ001", "sales_date": "2026-01-01"},
            {"workno": "RJ002", "sales_date": "2026-01-02"},
            {"workno": "RJ003", "sales_date": "2026-01-03"},
        ],
    )
    api.get_works = AsyncMock(
        return_value=[
            {
                "workno": "RJ001",
                "name": {"ja_JP": "RPGゲーム", "en_US": "Awesome RPG"},
                "work_type": "RPG",
                "maker": {"id": "RG1", "name": {"ja_JP": "Circle"}},
                "images": {"main": "//img.dlsite.jp/rj001.jpg", "thumb": "//img.dlsite.jp/t.jpg"},
                "pc_file_size": 524288000,
                "downloadable": True,
            },
            {
                "workno": "RJ002",
                "name": {"ja_JP": "ASMR音声"},
                "work_type": "SOU",
                "images": {"main": "//img.dlsite.jp/rj002.jpg"},
                "pc_file_size": 1000,
                "downloadable": True,
            },
            {
                "workno": "RJ003",
                "name": {"ja_JP": "ビジュアルノベル"},
                "work_type": "DNV",
                "images": {"main": "//img.dlsite.jp/rj003.jpg"},
                "pc_file_size": 2000000,
                "downloadable": True,
            },
        ],
    )

    reader = DlsiteLibraryReader(api=api, installed_loader=dict)
    games = await reader.get_library()

    assert [g.store_game_id for g in games] == ["RJ001", "RJ003"]
    assert games[0].title == "Awesome RPG"
    assert games[0].hero_url == "https://img.dlsite.jp/rj001.jpg"
    assert games[0].metadata["cover_url"] == "https://img.dlsite.jp/rj001.jpg"
    assert games[0].size_bytes == 524288000
    assert games[1].title == "ビジュアルノベル"


@pytest.mark.asyncio
async def test_dlsite_install_extracts_zip_writes_serial_and_uninstalls(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    # Build a fake downloaded zip archive
    src_zip = tmp_path / "downloaded.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("MyRPG/Game.exe", b"MZ" + b"\x00" * 4096)

    api = MagicMock(spec=DlsiteApiClient)
    api.resolve_download_plan = AsyncMock(
        return_value=DlsiteDownloadPlan(
            work_id="RJ999",
            urls=("https://www.dlsite.com/home/download/=/product_id/RJ999.html",),
            serial_numbers=(DlsiteSerialNumber(label="Serial", value="KEY-1234"),),
        ),
    )

    installer = DlsiteInstaller(
        api=api,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        work_lookup=lambda wid: {"title": "My RPG", "size_bytes": 1024} if wid == "RJ999" else None,
    )

    async def fake_download(plan: Any, *, staging: Path, **kwargs: Any) -> list[Path]:
        staging.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
        dest = staging / "RJ999.zip"
        dest.write_bytes(src_zip.read_bytes())
        return [dest]

    monkeypatch.setattr(installer, "_download_plan_files", fake_download)

    res = await installer.install_game("RJ999")
    assert res.success is True
    assert res.install_path is not None
    install_dir = Path(res.install_path)
    assert (install_dir / "MyRPG" / "Game.exe").is_file()
    assert res.metadata["exe_path"].endswith("Game.exe")
    serial_file = install_dir / ".unifideck_serial.txt"
    assert serial_file.is_file()
    assert "KEY-1234" in serial_file.read_text(encoding="utf-8")
    assert (serial_file.stat().st_mode & 0o777) == 0o600

    uninst = await installer.uninstall_game("RJ999")
    assert uninst.success is True
    assert not install_dir.exists()  # noqa: ASYNC240
    assert installer.get_install_info("RJ999") is None


def test_dlsite_store_metadata() -> None:
    bus = MagicMock()
    cache = MagicMock()
    store = DlsiteStore(bus=bus, cache=cache)
    assert store.store_info.name == "dlsite"
    assert store.store_info.display_name == "DLsite"
    assert store.store_info.supports_install is True


@pytest.mark.asyncio
async def test_extract_archive_rejects_zip_slip(tmp_path: Path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape.txt", b"pwned")
    with pytest.raises(RuntimeError, match="Unsafe zip entry"):
        await extract_archive(archive, tmp_path / "dest")
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.asyncio
async def test_unpack_or_stage_extracts_multiple_independent_archives(tmp_path: Path) -> None:
    z1 = tmp_path / "base.zip"
    z2 = tmp_path / "patch.zip"
    with zipfile.ZipFile(z1, "w") as zf:
        zf.writestr("Game.exe", b"MZ")
    with zipfile.ZipFile(z2, "w") as zf:
        zf.writestr("voice/01.ogg", b"OggS")

    out_dir = tmp_path / "out"
    await unpack_or_stage([z1, z2], out_dir)
    assert (out_dir / "Game.exe").is_file()
    assert (out_dir / "voice" / "01.ogg").is_file()


def test_split_volume_and_nsis_detection(tmp_path: Path) -> None:
    p1 = tmp_path / "RJ123.part1.exe"
    p2 = tmp_path / "RJ123.part2.rar"
    p1.write_bytes(b"MZ")
    p2.write_bytes(b"Rar!")
    assert _is_split_volume_set([p1, p2]) is True
    assert _is_split_volume_set([tmp_path / "a.zip", tmp_path / "b.zip"]) is False

    nsis = tmp_path / "Setup.exe"
    nsis.write_bytes(b"MZ" + b"\x00" * 512 + b"\xef\xbe\xad\xdeNullsoftInst")
    assert _is_nsis_installer(nsis) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["restricted-access-notice", "RJ259845.zip"])
async def test_dlsite_rejects_access_page_before_registration(
    tmp_path: Path, monkeypatch: Any, filename: str,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    api = MagicMock(spec=DlsiteApiClient)
    api.resolve_download_plan = AsyncMock(
        return_value=DlsiteDownloadPlan(work_id="RJ259845", urls=("https://www.dlsite.com/",)),
    )
    installer = DlsiteInstaller(
        api=api, work_lookup=None, default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
    )
    notice = tmp_path / filename
    notice.write_bytes(b'<!DOCTYPE html PUBLIC "XHTML"><html><title>Notice | DLsite</title>')
    monkeypatch.setattr(installer, "_download_plan_files", AsyncMock(return_value=[notice]))
    result = await installer.install_game("RJ259845")
    assert not result.success
    assert "DLsite" in result.error and "RJ259845" in result.error
    assert installer.get_install_info("RJ259845") is None
    assert not list((tmp_path / "Games").iterdir())


@pytest.mark.asyncio
async def test_dlsite_install_discards_partial_dir_on_exception(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    api = MagicMock(spec=DlsiteApiClient)
    api.resolve_download_plan = AsyncMock(
        return_value=DlsiteDownloadPlan(
            work_id="RJ888",
            urls=("https://www.dlsite.com/home/download/=/product_id/RJ888.html",),
        ),
    )
    installer = DlsiteInstaller(
        api=api,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        work_lookup=lambda wid: {"title": "Broken Archive"} if wid == "RJ888" else None,
    )

    async def fake_download(plan: Any, *, staging: Path, **kwargs: Any) -> list[Path]:
        staging.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
        bad = staging / "bad.zip"
        bad.write_bytes(b"PK\x03\x04corrupt")
        return [bad]

    monkeypatch.setattr(installer, "_download_plan_files", fake_download)

    res = await installer.install_game("RJ888")
    assert res.success is False
    assert not list((tmp_path / "Games").iterdir())


@pytest.mark.asyncio
async def test_dlsite_store_emits_session_expired_once_and_serial_toast(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    bus = MagicMock()
    bus.emit = AsyncMock()
    cache = MagicMock()
    store = DlsiteStore(bus=bus, cache=cache)

    store._library_reader.get_library = AsyncMock(  # type: ignore[method-assign]
        side_effect=DlsiteAuthError("expired"),
    )
    assert await store.get_library() is None
    assert await store.get_library() is None
    # One-shot warning per expiry streak
    assert bus.emit.await_count == 1
    assert bus.emit.await_args.args[0] == Events.LAUNCHER_STAGE
    assert bus.emit.await_args.kwargs["i18n_key"] == "toasts.dlsite.sessionExpired"
    assert bus.emit.await_args.kwargs["i18n_title_key"] == "toasts.header.dlsite"

    # Successful sync resets one-shot flag
    store._library_reader.get_library = AsyncMock(return_value=[])  # type: ignore[method-assign]
    assert await store.get_library() == []

    # Serial saved toast on install
    bus.emit.reset_mock()
    store._installer.install_game = AsyncMock(  # type: ignore[method-assign]
        return_value=MagicMock(
            success=True,
            metadata={"title": "Keyed VN", "serial_count": 1, "serial_path": str(tmp_path / "s")},
        ),
    )
    await store.install_game("VJ123")
    bus.emit.assert_awaited_once()
    assert bus.emit.await_args.kwargs["i18n_key"] == "toasts.dlsite.serialSaved"


@pytest.mark.asyncio
async def test_dlsite_store_check_for_updates_detects_revision_change(
    tmp_path: Path,
) -> None:
    from unifideck.stores.dlsite.store import DlsiteStore

    bus = MagicMock()
    bus.emit = AsyncMock()
    cache = MagicMock()
    store = DlsiteStore(bus=bus, cache=cache, config=None)
    store._sessions.has_session = lambda: True  # type: ignore[method-assign]
    store._installed_map = lambda: {  # type: ignore[method-assign]
        "RJ100": {"installed_revision": "2026-01-01|1.0|1000"},
        "RJ200": {"installed_revision": "2026-01-01|1.0|2000"},
        "RJ300": {"title": "Legacy install without revision"},
    }
    store._api.get_works = AsyncMock(  # type: ignore[method-assign]
        return_value=[
            {"workno": "RJ100", "update_date": "2026-02-01", "version": "1.1", "pc_file_size": 1200},
            {"workno": "RJ200", "update_date": "2026-01-01", "version": "1.0", "pc_file_size": 2000},
        ],
    )
    updatable = await store.check_for_updates()
    assert updatable == ["RJ100"]



@pytest.mark.parametrize("reply", [{"customer_id": "abc"}, None, {"cancelled": True}])
async def test_ardia_library_fallback_and_cancel(tmp_path, monkeypatch, reply):
    from unifideck.stores.dlsite import auth

    sessions = DlsiteSessionStore(str(tmp_path / "session.json"))
    api = DlsiteApiClient(sessions)
    browser = MagicMock()
    bus = MagicMock(emit=AsyncMock())
    orch = MagicMock(run_flow=AsyncMock(return_value=auth.AuthResult(success=True)))
    flow = DlsiteAuthFlow(bus, orch, sessions, api, lambda: browser)
    monkeypatch.setattr(auth, "cli_path", lambda: "ardia")
    query = AsyncMock(side_effect=[reply, [{"workno": "RJ123456"}], [{"title": "game"}]])
    monkeypatch.setattr(auth.ardia, "query", query)
    assert (await flow.start_auth()).metadata["browser_managed"]
    await flow._desktop_task
    flow._stop_steering()
    if reply is None:
        browser.launch_auth.assert_called_once_with(auth.LOGIN_URL)
    elif reply.get("cancelled"):
        assert not sessions.has_session()
        orch.run_flow.assert_not_awaited()
    else:
        assert sessions.uses_ardia and not sessions.cookies
        assert await api.get_sales() == [{"workno": "RJ123456"}]
        assert await api.get_works(["RJ123456"]) == [{"title": "game"}]
        query.assert_awaited_with("works", "abc", ["RJ123456"])
        monkeypatch.setattr(api, "validate_session", AsyncMock(return_value="other"))
        result = await flow._exchange_cookies(json.dumps([
            {"name": "__DLsite_SID", "value": "test", "domain": ".dlsite.com", "path": "/"},
        ]))
        assert result.error == "dlsite_account_mismatch"
        assert sessions.uses_ardia
