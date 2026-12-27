"""End-to-end unit tests for the Self-Hosted Store server and Unifideck connector."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from unifideck.core.types import Game
from unifideck.launcher.proton.handlers.jp_compat import needs_japanese_locale
from unifideck.services.artwork.store_metadata import (
    fetch_store_fallback_urls,
    fetch_store_urls,
)
from unifideck.services.metadata_store_native import fetch_store_native
from unifideck.stores.selfhosted.api import SelfHostedApiClient, normalize_server_url
from unifideck.stores.selfhosted.auth import (
    SelfHostedAuth,
    load_selfhosted_artwork_headers,
)
from unifideck.stores.selfhosted.install import SelfHostedInstaller
from unifideck.stores.selfhosted.library import SelfHostedLibraryReader

_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _load_server_module() -> Any:
    store_dir = Path(__file__).resolve().parents[2] / "tools" / "unifideck-store"
    if str(store_dir) not in sys.path:
        sys.path.insert(0, str(store_dir))
    spec = importlib.util.spec_from_file_location(
        "unifideck_store_server", store_dir / "server.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_sample_zip(exe_name: str = "System39.exe") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(exe_name, b"MZ" + b"\x00" * 64)
        zf.writestr("AliceStart.ini", b"[System]\nGameName=TenkaRan\n")
        zf.writestr("TenkaSA.ald", b"ALD\x00" * 16)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_server_strict_validation_and_range_download(tmp_path: Path) -> None:
    server_mod = _load_server_module()
    test_token = "test-bearer-value"  # noqa: S105
    app = server_mod.create_app(
        tmp_path / "games",
        store_name="AliceSoft Archive",
        api_token=test_token,
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    base_url = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {test_token}"}

    try:
        async with aiohttp.ClientSession() as session:
            # Unauthorized catalog request is rejected.
            async with session.get(f"{base_url}/api/v1/catalog") as resp:
                assert resp.status == 401

            # Putting incomplete metadata saves as draft, fails strict=true, and stays out of catalog.
            async with session.put(
                f"{base_url}/api/v1/games/tenka-ran?strict=true",
                headers=headers,
                json={"title": "Tenka Ran", "description": "Short"},
            ) as resp:
                assert resp.status == 422
                body = await resp.json()
                assert body["valid"] is False
                assert any("description" in err for err in body["errors"])
                assert any("cover" in err for err in body["errors"])
                assert any("files/" in err for err in body["errors"])

            async with session.get(f"{base_url}/api/v1/catalog", headers=headers) as resp:
                assert resp.status == 200
                cat = await resp.json()
                assert cat["games"] == []
                assert cat["invalid_count"] == 1

            # Provide valid full metadata, cover image, and archive.
            async with session.put(
                f"{base_url}/api/v1/games/tenka-ran",
                headers=headers,
                json={
                    "title": "Tenka Ran",
                    "original_title": "天下乱",
                    "description": "Classic AliceSoft freeware strategy RPG released under the AliceSoft Freeware Declaration.",
                    "developer": "AliceSoft",
                    "publisher": "AliceSoft",
                    "release_date": "1998-01-01",
                    "genres": ["Strategy", "RPG"],
                    "version": "1.0",
                    "exe_hint": "System39.exe",
                    "jp_compat": True,
                },
            ) as resp:
                assert resp.status == 200

            async with session.post(
                f"{base_url}/api/v1/games/tenka-ran/artwork/cover",
                headers={**headers, "Content-Type": "image/png"},
                data=_PNG_1X1,
            ) as resp:
                assert resp.status == 200

            archive_bytes = _make_sample_zip()
            async with session.put(
                f"{base_url}/api/v1/games/tenka-ran/files/tenka-ran.zip",
                headers=headers,
                data=archive_bytes,
            ) as resp:
                assert resp.status == 200
                up = await resp.json()
                assert up["valid"] is True
                assert up["sha256"] == hashlib.sha256(archive_bytes).hexdigest()

            # Range request returns 206 Partial Content.
            async with session.get(
                f"{base_url}/api/v1/games/tenka-ran/files/tenka-ran.zip",
                headers={**headers, "Range": "bytes=0-15"},
            ) as resp:
                assert resp.status == 206
                assert resp.headers["Content-Range"] == f"bytes 0-15/{len(archive_bytes)}"
                assert await resp.read() == archive_bytes[:16]

            # End-to-end Unifideck store connector: auth -> library -> install -> metadata -> artwork.
            api = SelfHostedApiClient()
            cfg_file = tmp_path / "selfhosted_config.json"
            auth = SelfHostedAuth(api, config_file=str(cfg_file))
            auth_res = await auth.start_auth(
                server_url=base_url, api_token=test_token, verify_ssl=False,
            )
            assert auth_res.success is True
            assert load_selfhosted_artwork_headers(str(cfg_file))["Authorization"] == f"Bearer {test_token}"

            installer = SelfHostedInstaller(
                api=api,
                auth=auth,
                default_install_root=str(tmp_path / "installed"),
                download_dir=str(tmp_path / "downloads"),
                game_lookup=None,
                library_refresher=None,
            )
            reader = SelfHostedLibraryReader(
                api=api, auth=auth, installed_loader=installer.get_installed,
            )
            installer._game_lookup = reader.get_cached_game
            installer._library_refresher = reader.get_library

            games = await reader.get_library()
            assert len(games) == 1
            game = games[0]
            assert game.store == "selfhosted"
            assert game.title == "Tenka Ran"
            assert game.original_title == "天下乱"
            assert game.metadata["jp_compat"] is True
            assert game.metadata["cover_url"].endswith("/api/v1/games/tenka-ran/artwork/cover")

            # Authoritative artwork URLs & native Steam metadata.
            art_urls = await fetch_store_urls("selfhosted", "tenka-ran", game.metadata)
            assert art_urls["grid"] == game.metadata["cover_url"]
            fallback_urls = fetch_store_fallback_urls("selfhosted", game.metadata)
            assert fallback_urls["hero"] == game.metadata["cover_url"]

            enriched = await fetch_store_native(game)
            assert enriched["developer"] == "AliceSoft"
            assert "Strategy" in enriched["genres"]
            assert "AliceSoft freeware" in enriched["description"]
            assert enriched["original_title"] == "天下乱"

            # Install + SHA-256 verification + exe_hint + AliceSoft JP detection.
            install_res = await installer.install_game("tenka-ran")
            assert install_res.success is True
            exe = Path(install_res.metadata["exe_path"])
            assert exe.name == "System39.exe"
            assert await asyncio.to_thread(exe.is_file)
            assert needs_japanese_locale(exe, "selfhosted") is True
            marker = installer.get_install_info("tenka-ran")
            assert marker is not None
            assert marker["jp_compat"] is True
    finally:
        await runner.cleanup()


def test_normalize_server_url_adds_https_and_rejects_empty() -> None:
    assert normalize_server_url("store.nephis.cloud/") == "https://store.nephis.cloud"
    assert normalize_server_url("http://172.16.0.149:9880/") == "http://172.16.0.149:9880"
    with pytest.raises(ValueError):
        normalize_server_url("   ")


@pytest.mark.asyncio
async def test_metadata_native_supports_selfhosted_genres() -> None:
    game = Game(
        app_id=12345,
        store="selfhosted",
        store_game_id="rance-1",
        title="Rance I",
        metadata={
            "description": "Classic RPG released as freeware by AliceSoft.",
            "developer": "AliceSoft",
            "publisher": "AliceSoft",
            "release_date": "1989",
            "genres": ["RPG", "Adventure"],
        },
    )
    enriched = await fetch_store_native(game)
    assert enriched["developer"] == "AliceSoft"
    assert enriched["genres"] == ["RPG", "Adventure"]
    assert 3 in enriched["store_tags"]
    assert 25 in enriched["store_tags"]
    assert json.dumps(enriched)


def test_selfhosted_api_uses_strict_certifi_ssl_context() -> None:
    import ssl

    from unifideck.core.net.ssl_helpers import ssl_ctx_strict
    from unifideck.stores.selfhosted.api import _ssl_option

    ctx = _ssl_option(True)
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx is ssl_ctx_strict()
    assert _ssl_option(False) is False
