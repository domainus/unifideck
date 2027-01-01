"""SGDB artwork fetcher — pure functions for the network layer.

Pure async functions: no ``self``, each takes its inputs
explicitly so HTTP and filesystem mechanics stay testable
independent of the service orchestrator.

Steam grid/ layout accepts both JPG and PNG for grid, hero
and icon, but the on-disk extension MUST match the actual
byte content — Steam's CEF readers fail silently when a PNG
payload is saved with a ``.jpg`` name (and vice versa).
``logo`` is the strict exception: Steam requires PNG for the
overlay because it relies on alpha transparency.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from unifideck.core.compat_bridge import to_unsigned

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
logger = logging.getLogger(__name__)

# Steam-preferred suffix per artwork kind. Used as the
# fallback when the URL gives no format hint, and as the
# "must-have" anchor for logos (where PNG is mandatory).
_KIND_SUFFIX = {
    "grid": "p.jpg",        # portrait box art (600x900)
    "grid_l": ".jpg",       # landscape header (920x430)
    "hero": "_hero.jpg",    # widescreen banner
    "logo": "_logo.png",    # transparent logo
    "icon": "_icon.jpg",    # small square icon
}

# Kinds for which Steam Deck accepts both .jpg and .png.
# Logo is excluded: Steam needs PNG (alpha overlay).
_FORMAT_FLEXIBLE_KINDS = frozenset({"grid", "grid_l", "hero", "icon"})

# The five canonical Steam-grid artwork kinds, in display order.
_ALL_KINDS = ("grid", "grid_l", "hero", "logo", "icon")


def _candidate_names(kind: str, unsigned: int) -> tuple[str, ...]:
    """On-disk filename candidates for ``kind`` under the unsigned appid.

    Both extensions are listed for every flexible kind because
    ``download_and_save`` picks the extension from the served MIME type,
    so a previous sync may have saved either flavour. Logo is PNG-first
    (Steam mandates PNG) but we also accept a stray ``.jpg`` so a
    store-provided logo isn't re-fetched forever. Mirrors staging's
    ``get_missing_artwork_types`` glob patterns.
    """
    if kind == "grid":
        return (f"{unsigned}p.jpg", f"{unsigned}p.png")
    if kind == "grid_l":
        return (f"{unsigned}.jpg", f"{unsigned}.png")
    if kind == "hero":
        return (f"{unsigned}_hero.jpg", f"{unsigned}_hero.png")
    if kind == "logo":
        return (f"{unsigned}_logo.png", f"{unsigned}_logo.jpg")
    if kind == "icon":
        return (f"{unsigned}_icon.png", f"{unsigned}_icon.jpg")
    return ()


async def get_missing_kinds(grid_dir: str, app_id: int) -> set[str]:
    """Return the set of the five artwork kinds NOT present on disk.

    Checks each kind individually (both ``.jpg`` and ``.png`` variants)
    rather than the coarse grid+hero gate :func:`has_artwork` used to
    apply. This is what lets a sync *backfill* the kinds a previous sync
    missed (logo / icon / landscape) instead of treating a game as
    "done" the moment grid+hero land — the regression that left the
    library with almost no icons and many partial covers.

    Args:
        grid_dir: absolute path to Steam's ``grid/`` directory.
        app_id: shortcut appid (signed or unsigned — normalised here).

    Returns:
        Subset of ``{"grid", "grid_l", "hero", "logo", "icon"}`` whose
        files are absent. Empty set means the game is fully covered.
        On an unreadable directory every kind reads as missing
        (``aio.is_file`` returns False on OSError), so the next sync
        retries — fail-open, never fail-silent.
    """
    from unifideck.core.io import async_file_ops as aio

    # Steam stores shortcut art under the *unsigned* 32-bit appid.
    unsigned = to_unsigned(app_id)
    grid_path = Path(grid_dir)
    missing: set[str] = set()
    for kind in _ALL_KINDS:
        present = False
        for name in _candidate_names(kind, unsigned):
            if await aio.is_file(str(grid_path / name)):
                present = True
                break
        if not present:
            missing.add(kind)
    return missing


def _url_extension(url: str) -> str:
    """Extract the lowercase file extension from a URL's path component.

    Pipeline:

    1. ``urlparse`` splits the URL into scheme/host/path/
       query/fragment — we only care about ``path``;
    2. ``Path(path).suffix`` returns the trailing extension
       *with* the leading dot (e.g. ``".PNG"``);
    3. ``.lower()`` normalises case so ``.PNG`` and
       ``.png`` are treated identically;
    4. ``.lstrip(".")`` drops the dot for clean
       equality checks downstream (``ext == "png"``).

    Query strings + fragments are silently ignored, which
    matters for signed CDN URLs like
    ``https://cdn.steamgriddb.com/grid.png?token=abc&v=2``
    where a naive ``url.endswith(".png")`` would return
    ``False`` and break the format-aware suffix logic.

    Args:
        url: full URL string (any scheme).

    Returns:
        Lowercase extension without the dot, e.g. ``"png"``,
        ``"jpg"``, ``"jpeg"``. Empty string when the URL
        path has no extension at all.
    """
    path = urlparse(url).path
    return Path(path).suffix.lower().lstrip(".")


def _suffix_for(kind: str, url: str) -> str:
    """Resolve the on-disk filename suffix matching an artwork download.

    Pipeline:

    1. ``kind == "logo"`` short-circuits to
       ``_logo.png`` — Steam mandates PNG for logos
       because the library renderer composites them over
       the hero with alpha blending, and a JPG would render
       as a solid white rectangle;
    2. Look up the Steam-preferred suffix from
       ``_KIND_SUFFIX``; unknown kind → ``.jpg`` (safe
       defensive default);
    3. If the kind is in ``_FORMAT_FLEXIBLE_KINDS``
       (grid/hero/icon) AND the URL extension is ``png``,
       swap the trailing ``.jpg`` for ``.png`` so the
       saved filename's extension matches the actual byte
       content. Otherwise keep the JPG default.

    The ``base.replace(".jpg", ".png")`` step is safe
    because every flexible-kind entry in ``_KIND_SUFFIX``
    ends in ``.jpg`` — there's no other ``.jpg``
    substring that could be accidentally matched.

    This function is the regression guard for the silent-
    skip bug: Steam's CEF artwork reader rejects files
    whose extension doesn't match their MIME signature,
    with no error logged anywhere — covers and heroes
    just don't render.

    Args:
        kind: artwork kind (``"grid"``, ``"hero"``,
            ``"logo"``, ``"icon"``, or arbitrary unknown).
        url: download URL — only inspected for its
            extension; never fetched here.

    Returns:
        On-disk suffix including the leading character
        (``p`` for grid, ``_hero`` for hero, etc) and
        the format-correct extension. Always a
        non-empty string.
    """
    if kind == "logo":
        return _KIND_SUFFIX["logo"]
    base = _KIND_SUFFIX.get(kind, ".jpg")
    ext = _url_extension(url)
    if kind in _FORMAT_FLEXIBLE_KINDS and ext == "png":
        return base.replace(".jpg", ".png")
    if kind == "icon" and ext == "ico":
        return base.replace(".jpg", ".ico")
    return base


async def has_artwork(grid_dir: str, app_id: int) -> bool:
    """Predicate: is the *complete* artwork set already present?

    Thin wrapper over :func:`get_missing_kinds` — True iff none of the
    five kinds is missing. This replaces the old grid+hero-only gate:
    treating a game as "done" once just grid+hero landed permanently
    stranded its logo / icon / landscape (the icon directory held 7
    files for 1196 shortcuts). Callers that need to fetch *only* the
    gaps should call :func:`get_missing_kinds` directly.

    Args:
        grid_dir: absolute path to Steam's ``grid/`` directory.
        app_id: Steam application id (signed or unsigned).

    Returns:
        True iff all five kinds are present on disk (jpg or png).
    """
    return not await get_missing_kinds(grid_dir, app_id)


async def delete_artwork_files(grid_dir: str, app_id: int) -> int:
    """Delete every grid artwork file for ``app_id`` — exist or not.

    All five kinds (grid, grid_l, hero, logo, icon) are written as
    ``<grid_dir>/<unsigned><suffix>`` (see ``_KIND_SUFFIX``), so a single
    ``<unsigned>*`` glob captures them regardless of which extensions
    were actually saved. No existence check is needed — the glob simply
    yields nothing when there's no art. Every Unifideck shortcut appid
    has bit ``0x80000000`` set, so the unsigned form is ≥ 2³¹ and never
    collides with a real Steam appid sharing the directory.

    Args:
        grid_dir: absolute path to Steam's ``grid/`` directory.
        app_id: shortcut appid (signed or unsigned — normalised here).

    Returns:
        Count of files unlinked.
    """
    import asyncio

    # Steam stores shortcut art under the *unsigned* 32-bit appid.
    unsigned = to_unsigned(app_id)

    def _sweep() -> int:
        base = Path(grid_dir)
        if not base.is_dir():
            return 0
        count = 0
        for match in base.glob(f"{unsigned}*"):
            if not match.is_file():
                continue
            try:
                match.unlink(missing_ok=True)
                count += 1
            except OSError:
                logger.exception(
                    "[artwork] unlink(%s) failed", match,
                )
        return count

    return await asyncio.to_thread(_sweep)


async def find_artwork_url(
    title: str,
    kind: str,
    api_key: str,
    config: ConfigManager | None,
) -> str | None:
    """Resolve the best SGDB artwork URL for a given game title + kind.

    Thin delegation wrapper over ``steam.steamgriddb.search_artwork``
    Two responsibilities:

    1. **Lazy import** of the SGDB client to keep this
       module's import graph clean — the SGDB module pulls
       in aiohttp + config helpers, neither of which we
       want loaded just because the artwork service was
       instantiated;
    2. **Exception barrier** — SGDB outages must NEVER
       block a library sync. Any exception coming out of
       ``search_artwork`` (network, JSON parse, auth, rate
       limit, malformed response) is caught, logged at
       DEBUG (not ERROR — this is expected behaviour
       during SGDB hiccups), and translated to ``None``.

    The caller treats ``None`` as "no artwork available
    right now, try again next sync" — there's no retry
    here because the service-level sync loop already
    drives the retry cadence.

    Args:
        title: game title to search for (caller is
            responsible for any normalisation —
            we pass it through verbatim).
        kind: artwork kind to fetch (``"grid"``,
            ``"hero"``, ``"logo"``, ``"icon"``); SGDB
            endpoints are resolved inside ``search_artwork``.
        api_key: SGDB API key (Bearer token). Empty
            string is acceptable — ``search_artwork``
            handles the "no key" case by returning None.
        config: optional ``ConfigManager`` for overriding
            the SGDB base URL (used in tests + when
            self-hosting an SGDB mirror).

    Returns:
        Absolute HTTPS URL of the highest-ranked artwork
        of the requested kind, or ``None`` on any failure
        mode (no key, no match, network error, malformed
        response, etc).
    """
    try:
        from unifideck.steam import steamgriddb
        return await steamgriddb.search_artwork(title, kind, api_key, config=config)
    except Exception as e:
        logger.debug("[ArtworkService] search failed (%s/%s): %s", title, kind, e)
        return None


async def _fetch_url_bytes(
    url: str,
    timeout: int,  # noqa: ASYNC109 — timeout is API value passed to underlying lib (urllib/aiohttp/subprocess), not an asyncio.timeout() wrapper
    *,
    session: Any = None,
    headers: dict[str, str] | None = None,
) -> bytes | None:
    """Download ``url`` and return its body bytes, or None on failure."""
    try:
        import aiohttp
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        req_kwargs: dict[str, Any] = {"timeout": client_timeout}
        if headers:
            req_kwargs["headers"] = headers
        if session is not None:
            async with session.get(url, **req_kwargs) as resp:
                if resp.status != 200:
                    return None
                return bytes(await resp.read())
        connector = aiohttp.TCPConnector(ssl=False)
        async with (
            aiohttp.ClientSession(connector=connector, timeout=client_timeout) as own_session,
            own_session.get(url, **req_kwargs) as resp,
        ):
            if resp.status != 200:
                return None
            return await resp.read()
    except Exception as e:
        logger.debug("[ArtworkService] download failed: %s", e)
        return None


def _normalize_artwork_payload(
    kind: str, url: str, data: bytes,
) -> tuple[bytes, str] | None:
    """Convert ``.ico``/WebP icons to compact RGBA PNG and match suffix to magic bytes."""
    from .ico_convert import PNG_SIGNATURE, normalize_icon_bytes

    if kind == "icon":
        normalized = normalize_icon_bytes(data)
        if normalized is None:
            return None
        if normalized.startswith(PNG_SIGNATURE):
            return normalized, "_icon.png"
        if normalized.startswith(b"\xff\xd8\xff"):
            return normalized, "_icon.jpg"
        return None

    suffix = _suffix_for(kind, url)
    if kind in _FORMAT_FLEXIBLE_KINDS:
        if data.startswith(PNG_SIGNATURE) and suffix.endswith(".jpg"):
            suffix = suffix[:-4] + ".png"
        elif data.startswith(b"\xff\xd8\xff") and suffix.endswith(".png"):
            suffix = suffix[:-4] + ".jpg"
    return data, suffix


def _mirror_icon_to_librarycache(grid_dir: str, unsigned: int, suffix: str, data: bytes) -> None:
    """Best-effort mirror ``<unsigned>_icon.*`` into Steam's ``appcache/librarycache``."""
    try:
        # grid_dir = <steam>/userdata/<uid>/config/grid → parents[3] = <steam>
        steam_root = Path(grid_dir).resolve().parents[3]
        cache_dir = steam_root / "appcache" / "librarycache"
        if not cache_dir.is_dir():
            return
        (cache_dir / f"{unsigned}{suffix}").write_bytes(data)
    except Exception:
        logger.debug("[ArtworkService] librarycache icon mirror skipped")


async def download_and_save(
    grid_dir: str,
    app_id: int,
    kind: str,
    url: str,
    timeout: int,  # noqa: ASYNC109 — timeout is API value passed to underlying lib (urllib/aiohttp/subprocess), not an asyncio.timeout() wrapper
    *,
    session: Any = None,
    headers: dict[str, str] | None = None,
) -> bool:
    """Download an artwork URL and save it to Steam's grid directory.

    Converts Windows ``.ico`` icon payloads to PNG and aligns the saved
    extension with actual magic bytes so Steam's Linux/macOS CEF client
    always renders the icon cleanly.
    """
    unsigned = to_unsigned(app_id)
    raw = await _fetch_url_bytes(url, timeout, session=session, headers=headers)
    if raw is None:
        return False
    normalized = _normalize_artwork_payload(kind, url, raw)
    if normalized is None:
        return False
    data, suffix = normalized
    target = str(Path(grid_dir) / f"{unsigned}{suffix}")
    from unifideck.core.io import async_file_ops as aio
    try:
        await aio.write_bytes(target, data)
        if kind == "icon":
            import asyncio

            stale_ico = Path(grid_dir) / f"{unsigned}_icon.ico"
            if stale_ico.is_file():
                stale_ico.unlink(missing_ok=True)
            await asyncio.to_thread(
                _mirror_icon_to_librarycache, grid_dir, unsigned, suffix, data,
            )
        return True
    except Exception as e:
        logger.warning("[ArtworkService] save failed: %s", e)
        return False


async def download_many_and_save(
    grid_dir: str,
    app_id: int,
    items: list[tuple[str, str]],
    timeout: int,  # noqa: ASYNC109 — timeout is API value passed to underlying lib
    *,
    downloader: Any = None,
    headers: dict[str, str] | None = None,
) -> list[tuple[str, bool]]:
    """Download multiple artwork kinds concurrently over one pooled session."""
    if not items:
        return []
    fn = downloader if downloader is not None else download_and_save
    if len(items) == 1:
        kind, url = items[0]
        ok = (
            await fn(grid_dir, app_id, kind, url, timeout, headers=headers)
            if fn is download_and_save
            else await fn(grid_dir, app_id, kind, url, timeout)
        )
        return [(kind, ok)]
    import asyncio
    if fn is not download_and_save:
        outcomes = await asyncio.gather(*(
            fn(grid_dir, app_id, kind, url, timeout) for kind, url in items
        ))
        return [(kind, bool(ok)) for (kind, _url), ok in zip(items, outcomes, strict=True)]

    import aiohttp
    connector = aiohttp.TCPConnector(ssl=False, limit=len(items))
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(connector=connector, timeout=client_timeout) as session:
        outcomes = await asyncio.gather(*(
            download_and_save(
                grid_dir, app_id, kind, url, timeout, session=session, headers=headers,
            )
            for kind, url in items
        ))
    return [(kind, ok) for (kind, _url), ok in zip(items, outcomes, strict=True)]


async def save_derived_cover_icon(grid_dir: str, app_id: int) -> bool:
    """Derive and save a 256×256 RGBA PNG icon from existing cover art on disk."""
    import asyncio

    from unifideck.core.io import async_file_ops as aio

    from .ico_convert import derive_icon_from_cover

    unsigned = to_unsigned(app_id)
    png_bytes = await asyncio.to_thread(derive_icon_from_cover, grid_dir, unsigned)
    if not png_bytes:
        return False
    try:
        await aio.write_bytes(str(Path(grid_dir) / f"{unsigned}_icon.png"), png_bytes)
        await asyncio.to_thread(
            _mirror_icon_to_librarycache, grid_dir, unsigned, "_icon.png", png_bytes,
        )
        return True
    except Exception:
        logger.debug("[ArtworkService] cover icon crop write failed for %d", unsigned)
        return False


def save_title_logo(grid_dir: str, app_id: int, title: str) -> bool:
    """Last resort for FANZA covers with no separate transparent wordmark."""
    import re
    import subprocess

    stem = Path(grid_dir) / f"{to_unsigned(app_id)}_logo"
    if any(stem.with_suffix(ext).exists() for ext in (".png", ".jpg")):
        return True
    # ImageMagick interprets @file, escapes and percent substitutions in captions.
    label = re.sub(r"[@%\\\x00-\x1f]", " ", title[:140]).strip()
    if not label:
        return False
    try:
        font = subprocess.check_output(
            ["fc-match", "-f", "%{file}", "sans:bold:lang=ja"], text=True, timeout=3,
        )
        data = subprocess.check_output([
            "magick", "-background", "none", "-font", font, "-gravity", "west",
            "-size", "920x330", "-fill", "white", "-stroke", "#111827",
            "-strokewidth", "2", "caption:" + label, "-trim", "+repage", "png:-",
        ], timeout=8, stderr=subprocess.DEVNULL)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        with stem.with_suffix(".png").open("xb") as stream:
            stream.write(data)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
