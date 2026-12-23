"""Unit tests for the JAST USA store connector (API, auth, library, installer)."""

from __future__ import annotations

import base64
import json
import time
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.stores.jastusa.api import (
    JastDownloadLink,
    JastUsaApiClient,
    JastUsaAuthError,
    parse_game_links,
    select_game_links,
    select_translation_id,
)
from unifideck.stores.jastusa.auth import JastUsaAuth, decode_jwt_exp
from unifideck.stores.jastusa.install import JastUsaInstaller
from unifideck.stores.jastusa.library import JastUsaLibraryReader
from unifideck.stores.jastusa.store import JastUsaStore


def _make_jwt(exp: float) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(
        json.dumps({"exp": int(exp)}).encode(),
    ).rstrip(b"=").decode()
    return f"{header}.{body}.sig"


# ── Pure helpers ──────────────────────────────────────────────────────────


def test_decode_jwt_exp() -> None:
    future = time.time() + 3600
    tok = _make_jwt(future)
    exp = decode_jwt_exp(tok)
    assert exp is not None
    assert abs(exp - int(future)) < 2
    assert decode_jwt_exp("not-a-jwt") is None


def test_select_translation_id_prefers_en_us() -> None:
    assert select_translation_id({"ja": {"id": 10}, "en_US": {"id": 20}}) == 20
    assert select_translation_id({"ja": {"id": 10}}) == 10
    assert select_translation_id({}) is None


def test_select_game_links_prefers_linux_then_windows_skips_mac() -> None:
    links = parse_game_links([
        {"gameId": 1, "gameLinkId": 11, "label": "Mac", "platforms": ["Mac"]},
        {"gameId": 1, "gameLinkId": 12, "label": "Win", "platforms": ["Windows"]},
        {"gameId": 1, "gameLinkId": 13, "label": "Lin", "platforms": ["Linux"]},
    ])
    chosen, prefer_native = select_game_links(links)
    assert [c.game_link_id for c in chosen] == [13]
    assert prefer_native is True

    win_only = [link for link in links if link.game_link_id != 13]
    chosen_w, native_w = select_game_links(win_only)
    assert [c.game_link_id for c in chosen_w] == [12]
    assert native_w is False

    mac_only = [link for link in links if link.game_link_id == 11]
    chosen_m, _ = select_game_links(mac_only)
    assert chosen_m == []


# ── Auth & Token Refresh ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_jastusa_auth_login_persists_without_password_and_refreshes(
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "jastusa_config.json"
    api = MagicMock(spec=JastUsaApiClient)
    expired_jwt = _make_jwt(time.time() - 60)
    fresh_jwt = _make_jwt(time.time() + 3600)

    api.authenticate = AsyncMock(
        return_value={
            "token": expired_jwt,
            "customer": "/api/v2/shop/customers/42",
            "refresh_token": "ref-1",
        },
    )
    api.refresh_access_token = AsyncMock(
        return_value={"token": fresh_jwt, "refresh_token": "ref-2"},
    )

    auth = JastUsaAuth(api, config_file=str(cfg_path))
    assert auth.is_authenticated() is False

    res = await auth.start_auth(
        email="player@example.com", password="secret-password",  # noqa: S106
    )
    assert res.success is True
    assert cfg_path.exists()
    assert (cfg_path.stat().st_mode & 0o777) == 0o600
    saved_text = cfg_path.read_text(encoding="utf-8")
    assert "secret-password" not in saved_text

    # Expired token triggers automatic refresh via refresh_token
    token = await auth.get_access_token()
    assert token == fresh_jwt
    api.refresh_access_token.assert_awaited_once_with("ref-1")

    out = await auth.logout()
    assert out.success is True
    assert not cfg_path.exists()


@pytest.mark.asyncio
async def test_jastusa_auth_rejects_invalid_credentials(tmp_path: Path) -> None:
    api = MagicMock(spec=JastUsaApiClient)
    api.authenticate = AsyncMock(side_effect=JastUsaAuthError("401"))
    auth = JastUsaAuth(api, config_file=str(tmp_path / "cfg.json"))

    res = await auth.start_auth(email="bad@example.com", password="wrong")  # noqa: S106
    assert res.success is False
    assert res.error == "invalid_credentials"


# ── Library & Artwork extraction ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_jastusa_library_parses_products_and_artwork(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    api = MagicMock(spec=JastUsaApiClient)
    api.get_user_games = AsyncMock(
        return_value=[
            {
                "game": {
                    "@id": "/api/v2/shop/games/79",
                    "translations": {"en_US": {"id": 348}},
                },
                "variant": {
                    "gameId": 79,
                    "productCode": "steins-gate",
                    "productName": "STEINS;GATE",
                    "imageCdnUrl": "https://cdn.jastusa.com",
                    "productImages": {
                        "0": {
                            "thumbnails": {
                                "tall": "https://cdn.jastusa.com/sg-tall.jpg",
                                "main": "https://cdn.jastusa.com/sg-main.jpg",
                                "background": "https://cdn.jastusa.com/sg-bg.jpg",
                            },
                        },
                    },
                },
            },
        ],
    )
    auth = MagicMock(spec=JastUsaAuth)
    auth.get_access_token = AsyncMock(return_value="jwt-token")

    reader = JastUsaLibraryReader(api=api, auth=auth, installed_loader=dict)
    games = await reader.get_library()

    assert len(games) == 1
    assert games[0].store_game_id == "79"
    assert games[0].title == "STEINS;GATE"
    assert games[0].metadata["cover_url"] == "https://cdn.jastusa.com/sg-tall.jpg"
    assert games[0].hero_url == "https://cdn.jastusa.com/sg-bg.jpg"
    cached = reader.get_cached_game("79")
    assert cached is not None
    assert cached["translation_id"] == 348


# ── Install & Uninstall pipeline ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_jastusa_install_and_uninstall_lifecycle(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    src_zip = tmp_path / "vn.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("SteinsGate/Game.exe", b"MZ" + b"\x00" * 4096)

    api = MagicMock(spec=JastUsaApiClient)
    api.get_game_translations = AsyncMock(
        return_value={
            "gamePathLinks": [
                {
                    "gameId": 79,
                    "gameLinkId": 501,
                    "label": "Game Archive",
                    "platforms": ["Windows"],
                    "version": "1.0",
                },
            ],
        },
    )
    auth = MagicMock(spec=JastUsaAuth)
    auth.get_access_token = AsyncMock(return_value="jwt-token")

    installer = JastUsaInstaller(
        api=api,
        auth=auth,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=lambda gid: {
            "game_id": "79",
            "title": "STEINS;GATE",
            "translation_id": 348,
        } if gid == "79" else None,
        library_refresher=AsyncMock(),
    )

    async def fake_download(
        token: str,
        links: list[JastDownloadLink],
        *,
        staging: Path,
        game_id: str,
        progress_callback: Any,
    ) -> list[Path]:
        staging.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
        dest = staging / "steins_gate.zip"
        dest.write_bytes(src_zip.read_bytes())
        return [dest]

    monkeypatch.setattr(installer, "_download_links", fake_download)

    res = await installer.install_game("79")
    assert res.success is True
    assert res.install_path is not None
    install_dir = Path(res.install_path)
    assert (install_dir / "SteinsGate" / "Game.exe").is_file()
    assert res.metadata["exe_path"].endswith("Game.exe")

    uninst = await installer.uninstall_game("79")
    assert uninst.success is True
    assert not install_dir.exists()  # noqa: ASYNC240
    assert installer.get_install_info("79") is None


def test_jastusa_store_metadata() -> None:
    bus = MagicMock()
    cache = MagicMock()
    store = JastUsaStore(bus=bus, cache=cache)
    assert store.store_info.name == "jastusa"
    assert store.store_info.display_name == "JAST USA"
    assert store.store_info.supports_install is True


async def test_jastusa_library_filters_steam_patches_and_r18_dlcs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    api = MagicMock()
    api.get_user_games = AsyncMock(
        return_value=[
            {
                "variant": {
                    "gameId": 718,
                    "productName": "Meteor World Actor",
                    "productCode": "srvn068",
                    "productUrlSlugs": {"en_US": "meteor-world-actor"},
                },
                "game": {"translations": {"en_US": {"id": 858, "locale": "en_US"}}},
            },
            {
                "variant": {
                    "gameId": 441,
                    "productName": "VenusBlood Frontier Fan Disc \u2013 AfterDays Ep. 5",
                    "productCode": "ninetail001_fan_ad5",
                    "productUrlSlugs": {"en_US": "venusblood-frontier-fan-disc-afterdays-ep-5"},
                },
                "game": {"translations": {"en_US": {"id": 484, "locale": "en_US"}}},
            },
            {
                "variant": {
                    "gameId": 842,
                    "productName": "Mojika: Truth Rears Its Ugly 18+ DLC",
                    "productCode": "jast060_dlc",
                    "productUrlSlugs": {
                        "en_US": "mojika-truth-rears-its-ugly-18-dlc",
                        "zh_Hans": "mojika-steam-dlc",
                    },
                },
                "game": {"translations": {"en_US": {"id": 1016, "locale": "en_US"}}},
            },
            {
                "variant": {
                    "gameId": 634,
                    "productName": "VenusBlood GAIA International 18+ Patch DLC [Steam]",
                    "productCode": "ninetail003_r18dlc",
                    "productUrlSlugs": {
                        "en_US": "venusblood-gaia-international-18-patch-dlc-steam",
                    },
                },
                "game": {"translations": {"en_US": {"id": 729, "locale": "en_US"}}},
            },
            {
                "variant": {
                    "gameId": 809,
                    "productName": "Yamizome Liberator 18+ \u2013 Content DLC",
                    "productCode": "jast062_dlc",
                },
                "game": {"translations": {"en_US": {"id": 981, "locale": "en_US"}}},
            },
            {
                "variant": {
                    "gameId": 999,
                    "productName": "Some VN - Steam Patch",
                    "productCode": "custom001",
                },
                "game": {"translations": {"en_US": {"id": 999, "locale": "en_US"}}},
            },
        ],
    )
    auth = MagicMock()
    auth.get_access_token = AsyncMock(return_value="tok")

    reader = JastUsaLibraryReader(api=api, auth=auth, installed_loader=dict)
    games = await reader.get_library()

    assert [g.store_game_id for g in games] == ["718", "441"]


def test_select_game_links_keeps_multipart_and_picks_latest_version() -> None:
    multipart = parse_game_links([
        {"gameId": 13, "gameLinkId": 1, "label": "Installer", "platforms": ["Windows"], "version": "v1.0"},
        {"gameId": 13, "gameLinkId": 2, "label": "Installer Part 1", "platforms": ["Windows"], "version": None},
        {"gameId": 13, "gameLinkId": 3, "label": "Installer Part 2", "platforms": ["Windows"], "version": None},
    ])
    chosen, prefer_native = select_game_links(multipart)
    assert prefer_native is False
    assert [c.game_link_id for c in chosen] == [1, 2, 3]

    multi_ver = parse_game_links([
        {"gameId": 99, "gameLinkId": 10, "label": "Game v1.2", "platforms": ["Windows"], "version": "v1.2"},
        {"gameId": 99, "gameLinkId": 11, "label": "Game v1.10", "platforms": ["Windows"], "version": "v1.10"},
        {"gameId": 99, "gameLinkId": 12, "label": "Game v1.0", "platforms": ["Windows"], "version": "v1.0"},
    ])
    chosen_v, _ = select_game_links(multi_ver)
    assert [c.game_link_id for c in chosen_v] == [11]


@pytest.mark.asyncio
async def test_jastusa_get_game_size_uses_non_marking_probe_and_caches(
    tmp_path: Path,
) -> None:
    meta: dict[str, dict[str, Any]] = {
        "79": {"game_id": "79", "title": "VN", "translation_id": 348},
    }
    api = MagicMock(spec=JastUsaApiClient)
    api.get_game_translations = AsyncMock(
        return_value={
            "gamePathLinks": [
                {"gameId": 79, "gameLinkId": 501, "label": "Part 1", "platforms": ["Windows"]},
                {"gameId": 79, "gameLinkId": 502, "label": "Part 2", "platforms": ["Windows"]},
            ],
        },
    )
    api.generate_download_link = AsyncMock(side_effect=["https://cdn/1", "https://cdn/2"])
    api.head_content_length = AsyncMock(side_effect=[1000, 2500])
    auth = MagicMock(spec=JastUsaAuth)
    auth.get_access_token = AsyncMock(return_value="jwt-token")

    def save_size(gid: str, size: int) -> None:
        meta[gid]["size_bytes"] = size

    installer = JastUsaInstaller(
        api=api,
        auth=auth,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=meta.get,
        library_refresher=AsyncMock(),
        size_saver=save_size,
    )

    size1 = await installer.get_game_size("79")
    assert size1 == 3500
    assert meta["79"]["size_bytes"] == 3500
    for call in api.generate_download_link.await_args_list:
        assert call.kwargs["mark_downloaded"] is False

    # Second call serves cached size without hitting the API again
    api.generate_download_link.reset_mock()
    size2 = await installer.get_game_size("79")
    assert size2 == 3500
    api.generate_download_link.assert_not_awaited()


@pytest.mark.asyncio
async def test_jastusa_generate_link_refreshes_expired_jwt(tmp_path: Path) -> None:
    api = MagicMock(spec=JastUsaApiClient)
    api.generate_download_link = AsyncMock(
        side_effect=[JastUsaAuthError("401"), "https://cdn/fresh"],
    )
    auth = MagicMock(spec=JastUsaAuth)
    auth.get_access_token = AsyncMock(return_value="fresh-jwt")
    installer = JastUsaInstaller(
        api=api,
        auth=auth,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=lambda _: None,
        library_refresher=AsyncMock(),
    )
    link = JastDownloadLink(game_id=1, game_link_id=2, label="Part 1", platforms=("Windows",))
    url, new_tok = await installer._generate_link_with_refresh("stale-jwt", link)
    assert url == "https://cdn/fresh"
    assert new_tok == "fresh-jwt"
    auth.get_access_token.assert_awaited_once_with(force_refresh=True)


@pytest.mark.asyncio
async def test_jastusa_install_uses_ascii_dir_and_discards_partial_on_error(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    api = MagicMock(spec=JastUsaApiClient)
    api.get_game_translations = AsyncMock(
        return_value={
            "gamePathLinks": [
                {"gameId": 88, "gameLinkId": 1, "label": "Archive", "platforms": ["Windows"]},
            ],
        },
    )
    auth = MagicMock(spec=JastUsaAuth)
    auth.get_access_token = AsyncMock(return_value="jwt")
    installer = JastUsaInstaller(
        api=api,
        auth=auth,
        default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"),
        game_lookup=lambda gid: {
            "game_id": "88",
            "title": "【日本語】Visual Novel",
            "translation_id": 88,
        },
        library_refresher=AsyncMock(),
    )

    async def fake_bad_download(*args: Any, staging: Path, **kwargs: Any) -> list[Path]:
        staging.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
        bad = staging / "bad.zip"
        bad.write_bytes(b"PK\x03\x04corrupt")
        return [bad]

    monkeypatch.setattr(installer, "_download_links", fake_bad_download)
    res = await installer.install_game("88")
    assert res.success is False
    assert not list((tmp_path / "Games").iterdir())


@pytest.mark.asyncio
async def test_jastusa_store_check_for_updates_detects_link_revision_change() -> None:
    from unifideck.stores.jastusa.api import JastDownloadLink
    from unifideck.stores.jastusa.install import jast_links_revision
    from unifideck.stores.jastusa.store import JastUsaStore

    bus = MagicMock()
    cache = MagicMock()
    store = JastUsaStore(bus=bus, cache=cache, config=None)
    store._auth.is_authenticated = lambda: True  # type: ignore[method-assign]
    store._auth.get_access_token = AsyncMock(return_value="tok")  # type: ignore[method-assign]
    old_link = JastDownloadLink(1, 10, "Game v1.0", ("windows",), "1.0")
    new_link = JastDownloadLink(1, 11, "Game v1.1", ("windows",), "1.1")
    same_link = JastDownloadLink(2, 20, "Other v1.0", ("windows",), "1.0")

    store._installed_map = lambda: {  # type: ignore[method-assign]
        "1": {"installed_revision": jast_links_revision([old_link])},
        "2": {"installed_revision": jast_links_revision([same_link])},
    }
    cached_games = {
        "1": {"translation_id": 101},
        "2": {"translation_id": 202},
    }
    store._library_reader.get_cached_game = cached_games.get  # type: ignore[method-assign]

    async def fake_translations(_tok: str, tid: int) -> dict[str, Any]:
        target = new_link if tid == 101 else same_link
        return {
            "gamePathLinks": [
                {
                    "gameId": target.game_id,
                    "gameLinkId": target.game_link_id,
                    "label": target.label,
                    "platforms": list(target.platforms),
                    "version": target.version,
                },
            ],
        }

    store._api.get_game_translations = AsyncMock(side_effect=fake_translations)  # type: ignore[method-assign]
    updatable = await store.check_for_updates()
    assert updatable == ["1"]



@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "reason"), [
    (b"<html><form>Login</form></html>", "login expired"),
    (b"<html>Unavailable</html>", "web page"),
    (b"PK\x03\x04truncated", "incomplete"),
    (b"", "incomplete"),
    (b"Not a real executable", "launch target"),
])
async def test_jast_rejects_bad_payload_before_registering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: bytes, reason: str,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    installer = JastUsaInstaller(
        api=MagicMock(), auth=MagicMock(), default_install_root=str(tmp_path / "Games"),
        download_dir=str(tmp_path / "staging"), game_lookup=None, library_refresher=None,
    )
    game = tmp_path / "Game.exe"
    game.write_bytes(payload)
    monkeypatch.setattr(installer, "_fetch_selected_links", AsyncMock(return_value=("Game", [], False, "token")))
    monkeypatch.setattr(installer, "_download_links", AsyncMock(return_value=[game]))
    result = await installer.install_game("79")
    assert not result.success and reason in (result.error or "")
    assert installer.get_install_info("79") is None
    assert not list((tmp_path / "Games").iterdir())
