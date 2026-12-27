"""Unifideck Self-Hosted Store HTTP server.

Lightweight, zero-database, agent-first store server backed by plain game
folders on disk (``/data/games/<slug>/``). Supports:

- Strict validation for published catalog entries (title, description, cover,
  and downloadable archive required).
- Full JSON CRUD API + JSON Schema endpoint (``GET /api/v1/schema``).
- Remote URL artwork import and multipart / raw streaming uploads.
- HTTP ``Range`` (206 Partial Content) archive downloads for resumable
  transfers in Unifideck.
- Optional Bearer API token authentication (``STORE_API_TOKEN``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from catalog import (
    ARTWORK_KINDS,
    StoreCatalog,
    detect_image_mime,
    game_json_schema,
    is_safe_filename,
    is_valid_slug,
    resolve_within,
    validate_image_file,
)
from ui import render_ui_html

logger = logging.getLogger("unifideck-store")

SERVER_VERSION = "1.0.0"
_REMOTE_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_MAX_ARTWORK_BYTES = 25 * 1024 * 1024  # 25 MiB
_STREAM_CHUNK = 1024 * 1024  # 1 MiB


def _token_ok(request: web.Request, api_token: str) -> bool:
    if not api_token:
        return True
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return hmac.compare_digest(header[7:].strip(), api_token)
    query_tok = request.query.get("token", "")
    return bool(query_tok) and hmac.compare_digest(query_tok, api_token)


def _parse_range_header(raw: str, total_size: int) -> tuple[int, int] | None:
    """Parse a single ``bytes=start-end`` Range header."""
    if not raw.startswith("bytes="):
        return None
    spec = raw[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start, end = max(0, total_size - suffix), total_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else total_size - 1
    except ValueError:
        return None
    if start < 0 or end < start or start >= total_size:
        return None
    return (start, min(end, total_size - 1))


async def _fetch_remote_image(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise web.HTTPBadRequest(text="Artwork URL must be http:// or https://")
    timeout = aiohttp.ClientTimeout(total=30)
    async with (
        aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _REMOTE_UA}) as session,
        session.get(url) as resp,
    ):
        if resp.status != 200:
            raise web.HTTPBadRequest(text=f"Remote artwork URL returned HTTP {resp.status}")
        buf = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            buf.extend(chunk)
            if len(buf) > _MAX_ARTWORK_BYTES:
                raise web.HTTPRequestEntityTooLarge(
                    max_size=_MAX_ARTWORK_BYTES, actual_size=len(buf),
                )
        return bytes(buf)


async def _read_artwork_payload(request: web.Request) -> bytes | web.Response:
    ctype = (request.content_type or "").lower()
    if ctype == "application/json":
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)
        url = str(body.get("url") or "").strip() if isinstance(body, dict) else ""
        if not url:
            return web.json_response({"error": "missing_url"}, status=400)
        return await _fetch_remote_image(url)
    if ctype.startswith("multipart/"):
        reader = await request.multipart()
        part = await reader.next()
        if part is None:
            return web.json_response({"error": "empty_multipart"}, status=400)
        buf = bytearray()
        while True:
            chunk = await part.read_chunk(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > _MAX_ARTWORK_BYTES:
                return web.json_response({"error": "artwork_too_large"}, status=413)
        return bytes(buf)
    return await request.read()


class StoreHandlers:
    """Route handlers for the Self-Hosted Store HTTP server."""

    def __init__(
        self,
        catalog: StoreCatalog,
        *,
        store_name: str,
        api_token: str,
        public_url: str,
    ) -> None:
        self.catalog = catalog
        self.store_name = store_name
        self.api_token = api_token
        self.public_url = public_url

    def _base_url(self, request: web.Request) -> str:
        if self.public_url:
            return self.public_url.rstrip("/")
        proto = request.headers.get("X-Forwarded-Proto", request.scheme)
        host = request.headers.get("X-Forwarded-Host", request.host)
        return f"{proto}://{host}".rstrip("/")

    async def handle_ui(self, _request: web.Request) -> web.Response:
        return web.Response(
            text=render_ui_html(self.store_name, bool(self.api_token)),
            content_type="text/html",
        )

    async def handle_healthz(self, _request: web.Request) -> web.Response:
        records = self.catalog.scan_all()
        valid = sum(1 for r in records if r.valid)
        return web.json_response(
            {
                "ok": True,
                "version": SERVER_VERSION,
                "store_name": self.store_name,
                "valid_games": valid,
                "invalid_games": len(records) - valid,
            }
        )

    async def handle_info(self, request: web.Request) -> web.Response:
        records = self.catalog.scan_all()
        valid = sum(1 for r in records if r.valid)
        base = self._base_url(request)
        return web.json_response(
            {
                "ok": True,
                "version": SERVER_VERSION,
                "store_name": self.store_name,
                "auth_required": bool(self.api_token),
                "valid_games": valid,
                "invalid_games": len(records) - valid,
                "catalog_url": f"{base}/api/v1/catalog",
                "schema_url": f"{base}/api/v1/schema",
            }
        )

    async def handle_schema(self, _request: web.Request) -> web.Response:
        return web.json_response(game_json_schema())

    async def handle_catalog(self, request: web.Request) -> web.Response:
        base = self._base_url(request)
        records = self.catalog.scan_all()
        valid_games = [r.to_catalog_dict(base) for r in records if r.valid]
        return web.json_response(
            {
                "store_name": self.store_name,
                "version": SERVER_VERSION,
                "games": valid_games,
                "invalid_count": len(records) - len(valid_games),
            }
        )

    async def handle_validation(self, request: web.Request) -> web.Response:
        base = self._base_url(request)
        records = self.catalog.scan_all()
        return web.json_response(
            {
                "store_name": self.store_name,
                "valid": [r.to_validation_dict(base) for r in records if r.valid],
                "invalid": [r.to_validation_dict(base) for r in records if not r.valid],
            }
        )

    async def handle_get_game(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        if not is_valid_slug(slug):
            return web.json_response({"error": "invalid_slug"}, status=400)
        folder = self.catalog.game_dir(slug)
        if not folder.is_dir():
            return web.json_response({"error": "not_found"}, status=404)
        rec, _ = self.catalog.inspect_game(slug)
        return web.json_response(rec.to_validation_dict(self._base_url(request)))

    async def handle_put_game(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        if not is_valid_slug(slug):
            return web.json_response({"error": "invalid_slug"}, status=400)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "body_must_be_object"}, status=400)

        manifest = {**body, "id": slug}
        folder = self.catalog.game_dir(slug)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "files").mkdir(exist_ok=True)
        tmp = folder / ".game.json.tmp"
        tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(folder / "game.json")

        rec, _ = self.catalog.inspect_game(slug)
        strict = request.query.get("strict", "").lower() in ("1", "true", "yes")
        status = 422 if strict and not rec.valid else 200
        return web.json_response(
            {"saved": True, **rec.to_validation_dict(self._base_url(request))},
            status=status,
        )

    async def handle_delete_game(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        if not is_valid_slug(slug):
            return web.json_response({"error": "invalid_slug"}, status=400)
        folder = self.catalog.game_dir(slug)
        if not folder.is_dir():
            return web.json_response({"error": "not_found"}, status=404)
        shutil.rmtree(folder)
        return web.json_response({"deleted": True, "id": slug})

    async def handle_upload_artwork(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        kind = request.match_info["kind"]
        if not is_valid_slug(slug):
            return web.json_response({"error": "invalid_slug"}, status=400)
        if kind not in ARTWORK_KINDS:
            return web.json_response({"error": f"invalid_artwork_kind: {kind}"}, status=400)

        payload = await _read_artwork_payload(request)
        if isinstance(payload, web.Response):
            return payload

        detected = detect_image_mime(payload)
        if detected is None:
            return web.json_response(
                {"error": "unsupported_image_format (PNG, JPEG, or WebP required)"},
                status=400,
            )
        mime, ext = detected
        if kind == "logo" and mime != "image/png":
            return web.json_response({"error": "logo_must_be_png"}, status=400)

        folder = self.catalog.game_dir(slug)
        folder.mkdir(parents=True, exist_ok=True)
        for old_ext in (".png", ".jpg", ".jpeg", ".webp"):
            old = folder / f"{kind}{old_ext}"
            if old.is_file() and old_ext != ext:
                old.unlink()
        target = folder / f"{kind}{ext}"
        tmp = folder / f".{kind}{ext}.tmp"
        tmp.write_bytes(payload)
        tmp.replace(target)

        rec, _ = self.catalog.inspect_game(slug)
        return web.json_response(
            {
                "saved": True,
                "kind": kind,
                "filename": target.name,
                "mime": mime,
                "size": len(payload),
                "valid": rec.valid,
                "errors": rec.errors,
            }
        )

    async def handle_get_artwork(self, request: web.Request) -> web.StreamResponse:
        slug = request.match_info["slug"]
        kind = request.match_info["kind"]
        if not is_valid_slug(slug) or kind not in ARTWORK_KINDS:
            return web.json_response({"error": "not_found"}, status=404)
        folder = self.catalog.game_dir(slug)
        if not folder.is_dir():
            return web.json_response({"error": "not_found"}, status=404)
        rec, _ = self.catalog.inspect_game(slug)
        art_path = rec.artwork.get(kind)
        if art_path is None or not art_path.is_file():
            return web.json_response({"error": "artwork_not_found"}, status=404)
        detected = validate_image_file(art_path)
        mime = detected[0] if detected else "application/octet-stream"
        st = art_path.stat()
        etag = f'"{st.st_size}-{st.st_mtime_ns}"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={"ETag": etag})
        return web.FileResponse(
            art_path,
            headers={
                "Content-Type": mime,
                "ETag": etag,
                "Cache-Control": "public, max-age=300",
            },
        )

    async def _stream_save_file(
        self, slug: str, filename: str, chunk_iter: Any,
    ) -> web.Response:
        if not is_valid_slug(slug):
            return web.json_response({"error": "invalid_slug"}, status=400)
        if not is_safe_filename(filename):
            return web.json_response({"error": "invalid_filename"}, status=400)
        files_dir = self.catalog.game_dir(slug) / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        target = resolve_within(files_dir, filename)
        if target is None:
            return web.json_response({"error": "invalid_filename"}, status=400)

        tmp = files_dir / f".{filename}.part"
        hasher = hashlib.sha256()
        written = 0
        try:
            with tmp.open("wb") as fh:
                async for chunk in chunk_iter:
                    fh.write(chunk)
                    hasher.update(chunk)
                    written += len(chunk)
            if written == 0:
                tmp.unlink(missing_ok=True)
                return web.json_response({"error": "empty_file"}, status=400)
            tmp.replace(target)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

        rec, _ = self.catalog.inspect_game(slug)
        return web.json_response(
            {
                "saved": True,
                "filename": filename,
                "size": written,
                "sha256": hasher.hexdigest(),
                "valid": rec.valid,
                "errors": rec.errors,
            }
        )

    async def handle_put_file(self, request: web.Request) -> web.Response:
        return await self._stream_save_file(
            request.match_info["slug"],
            request.match_info["filename"],
            request.content.iter_chunked(_STREAM_CHUNK),
        )

    async def handle_post_file(self, request: web.Request) -> web.Response:
        reader = await request.multipart()
        part = await reader.next()
        if part is None or not part.filename:
            return web.json_response({"error": "missing_file_part"}, status=400)

        async def _part_chunks() -> Any:
            while True:
                chunk = await part.read_chunk(_STREAM_CHUNK)
                if not chunk:
                    break
                yield chunk

        return await self._stream_save_file(
            request.match_info["slug"],
            Path(part.filename).name,
            _part_chunks(),
        )

    async def handle_delete_file(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        filename = request.match_info["filename"]
        if not is_valid_slug(slug) or not is_safe_filename(filename):
            return web.json_response({"error": "invalid_request"}, status=400)
        target = resolve_within(self.catalog.game_dir(slug) / "files", filename)
        if target is None or not target.is_file():
            return web.json_response({"error": "not_found"}, status=404)
        target.unlink()
        return web.json_response({"deleted": True, "id": slug, "filename": filename})

    async def handle_download_file(self, request: web.Request) -> web.StreamResponse:
        slug = request.match_info["slug"]
        filename = request.match_info["filename"]
        if not is_valid_slug(slug) or not is_safe_filename(filename):
            return web.json_response({"error": "not_found"}, status=404)
        target = resolve_within(self.catalog.game_dir(slug) / "files", filename)
        if target is None or not target.is_file():
            return web.json_response({"error": "not_found"}, status=404)

        st = target.stat()
        total = st.st_size
        etag = f'"{total}-{st.st_mtime_ns}"'
        base_headers = {
            "Accept-Ranges": "bytes",
            "ETag": etag,
            "Content-Disposition": f'attachment; filename="{filename}"',
        }
        range_hdr = request.headers.get("Range")
        if_range = request.headers.get("If-Range")
        if range_hdr and (not if_range or if_range == etag):
            return await self._serve_range(request, target, total, range_hdr, base_headers)
        return await self._serve_full(request, target, total, base_headers)

    async def _serve_range(
        self,
        request: web.Request,
        target: Path,
        total: int,
        range_hdr: str,
        base_headers: dict[str, str],
    ) -> web.StreamResponse:
        parsed = _parse_range_header(range_hdr, total)
        if parsed is None:
            return web.Response(
                status=416,
                headers={"Content-Range": f"bytes */{total}", **base_headers},
            )
        start, end = parsed
        length = end - start + 1
        resp = web.StreamResponse(
            status=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(length),
                "Content-Type": "application/octet-stream",
                **base_headers,
            },
        )
        await resp.prepare(request)
        with target.open("rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(_STREAM_CHUNK, remaining))
                if not chunk:
                    break
                await resp.write(chunk)
                remaining -= len(chunk)
        await resp.write_eof()
        return resp

    async def _serve_full(
        self,
        request: web.Request,
        target: Path,
        total: int,
        base_headers: dict[str, str],
    ) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Length": str(total),
                "Content-Type": "application/octet-stream",
                **base_headers,
            },
        )
        await resp.prepare(request)
        if request.method != "HEAD":
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(_STREAM_CHUNK)
                    if not chunk:
                        break
                    await resp.write(chunk)
        await resp.write_eof()
        return resp


def create_app(
    data_dir: Path,
    *,
    store_name: str = "Self-Hosted Store",
    api_token: str = "",
    public_url: str = "",
) -> web.Application:
    catalog = StoreCatalog(data_dir)
    handlers = StoreHandlers(
        catalog, store_name=store_name, api_token=api_token, public_url=public_url,
    )

    @web.middleware
    async def auth_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path in ("/", "/healthz"):
            return await handler(request)
        if not _token_ok(request, api_token):
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    app = web.Application(middlewares=[auth_middleware], client_max_size=_MAX_ARTWORK_BYTES)
    app[web.AppKey("catalog", StoreCatalog)] = catalog
    app.add_routes(
        [
            web.get("/", handlers.handle_ui),
            web.get("/healthz", handlers.handle_healthz),
            web.get("/api/v1/info", handlers.handle_info),
            web.get("/api/v1/schema", handlers.handle_schema),
            web.get("/api/v1/catalog", handlers.handle_catalog),
            web.get("/api/v1/validation", handlers.handle_validation),
            web.get("/api/v1/games/{slug}", handlers.handle_get_game),
            web.put("/api/v1/games/{slug}", handlers.handle_put_game),
            web.delete("/api/v1/games/{slug}", handlers.handle_delete_game),
            web.get("/api/v1/games/{slug}/artwork/{kind}", handlers.handle_get_artwork),
            web.post("/api/v1/games/{slug}/artwork/{kind}", handlers.handle_upload_artwork),
            web.post("/api/v1/games/{slug}/files", handlers.handle_post_file),
            web.put("/api/v1/games/{slug}/files/{filename}", handlers.handle_put_file),
            web.get("/api/v1/games/{slug}/files/{filename}", handlers.handle_download_file),
            web.delete("/api/v1/games/{slug}/files/{filename}", handlers.handle_delete_file),
        ]
    )
    return app


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    data_dir = Path(os.environ.get("STORE_DATA_DIR", "/data/games"))
    host = os.environ.get("STORE_HOST", "0.0.0.0")  # noqa: S104
    port = int(os.environ.get("STORE_PORT", "9880"))
    store_name = os.environ.get("STORE_NAME", "Self-Hosted Store").strip() or "Self-Hosted Store"
    api_token = os.environ.get("STORE_API_TOKEN", "").strip()
    public_url = os.environ.get("STORE_PUBLIC_URL", "").strip()

    logger.info(
        "Starting Unifideck Self-Hosted Store (%s) on %s:%d data_dir=%s auth=%s",
        store_name,
        host,
        port,
        data_dir,
        "token" if api_token else "open",
    )
    app = create_app(
        data_dir,
        store_name=store_name,
        api_token=api_token,
        public_url=public_url,
    )
    web.run_app(app, host=host, port=port, access_log=None)


if __name__ == "__main__":
    main()
