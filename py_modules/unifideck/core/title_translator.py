"""core/title_translator.py — Foreign game title translation for Steam shortcuts.

Translates non-Latin game titles (Japanese, Chinese, Korean, Cyrillic, etc.)
into a configured target language (default ``"en"``) before Steam shortcut
reconciliation, while preserving ``game.original_title`` so switching back to
``"original"`` cleanly restores store-native names.

Design notes:
- English titles containing symbols/accents (``™``, ``®``, ``’``, ``ō``, ``ü``)
  are never touched — detection matches foreign scripts specifically.
- Leading store promo brackets (``【English.ver】``, ``【DLsiteアワード...】``,
  ``【フルボイス】``) are stripped deterministically before translation.
- Translations are persisted in ``title_translation_cache.json`` next to
  ``games.map`` so each title translates once across syncs.
- Supports a zero-config Google Translate GTX default and an optional
  OpenAI-compatible ``/v1/chat/completions`` endpoint (homelab or API).
"""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp

from unifideck.config.config_persistence import atomic_write_json, load_json_layer
from unifideck.core.net.ssl_helpers import network_reachable, ssl_ctx_strict
from unifideck.core.title_localization import lookup_vndb_title
from unifideck.utils.paths import get_games_map_path

if TYPE_CHECKING:
    from .types import Game

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_CONCURRENCY = 4
_TIMEOUT_SECONDS = 8.0
_CACHE_FILENAME = "title_translation_cache.json"
_LOC_MISS_SENTINEL = "__mt__"

# Foreign scripts only (CJK, Kana, Hangul, Cyrillic, Arabic/Hebrew, Devanagari, Thai).
# Deliberately excludes Latin diacritics and trademark/punctuation symbols.
_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af"
    r"\u0400-\u04ff\u0590-\u06ff\u0900-\u097f\u0e00-\u0e7f]"
)

# Leading store promo brackets commonly prepended on DLsite / FANZA listings.
_PROMO_BRACKET_RE = re.compile(r"^\s*(?:【[^】]{1,48}】\s*)+")
_SMALL_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in",
    "into", "nor", "of", "on", "or", "per", "the", "to", "with",
})
_WS_RE = re.compile(r"\s+")
_TILDE_SPACE_RE = re.compile(r"\s*([~〜])\s*")


def has_foreign_script(text: str) -> bool:
    """Return True when *text* contains non-Latin script characters."""
    return bool(text and _FOREIGN_SCRIPT_RE.search(text))


def strip_promo_tags(title: str) -> str:
    """Remove leading store promotions and trailing award notices when a title remains."""
    cleaned = _PROMO_BRACKET_RE.sub("", title).strip()
    cleaned = re.sub(r"【萌えゲーアワード[^】]{0,64}】$", "", cleaned).strip()
    return cleaned if cleaned else title.strip()


def normalize_translated_title(text: str) -> str:
    """Normalize whitespace, tilde spacing, and capitalization on translated titles."""
    line = _WS_RE.sub(" ", text.strip().splitlines()[0] if text.strip() else "")
    line = line.strip('"\' ')
    line = _TILDE_SPACE_RE.sub(" ~", line)
    if line.startswith("~") and not text.lstrip().startswith(("~", "〜")):
        line = line.lstrip("~").strip()
    # Close trailing tilde cleanly (`Title ~Subtitle ~` -> `Title ~Subtitle~`).
    line = re.sub(r"\s+~$", "~", line)
    if not line:
        return ""
    if line == line.lower():
        return _title_case_line(line)
    # Capitalize the very first alphabetic character if it started lowercase.
    if line[0].islower():
        return line[0].upper() + line[1:]
    return line


def _title_case_line(line: str) -> str:
    words = line.split(" ")
    out: list[str] = []
    for idx, word in enumerate(words):
        bare = word.lstrip("~([\"'")
        prefix = word[: len(word) - len(bare)]
        if idx > 0 and bare.lower() in _SMALL_WORDS:
            out.append(word)
        elif bare:
            out.append(prefix + bare[0].upper() + bare[1:])
        else:
            out.append(word)
    return " ".join(out)


def _cache_path(config: Any) -> Path:
    return Path(get_games_map_path(config)).parent / _CACHE_FILENAME


def _load_cache(path: Path) -> dict[str, str]:
    raw = load_json_layer(path)
    return {
        str(k): str(v)
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }


def _save_cache(path: Path, cache: dict[str, str]) -> None:
    try:
        atomic_write_json(path, cache)
    except OSError as exc:
        logger.warning("[TitleTranslator] failed to save cache: %s", exc)


def _config_str(config: Any, key: str, default: str) -> str:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if not callable(getter):
        return default
    val = getter(key, default)
    return str(val).strip() if isinstance(val, str) and val.strip() else default


def _target_language(config: Any) -> str:
    raw = _config_str(config, "sync.title_language", "en")
    if raw.lower() in ("original", "none", "off"):
        return "original"
    return raw


def _translation_settings(config: Any) -> tuple[str, str, str, str]:
    provider = _config_str(config, "sync.title_translation_provider", "google").lower()
    endpoint = _config_str(config, "sync.title_translation_endpoint", "")
    model = _config_str(config, "sync.title_translation_model", "")
    api_key = _config_str(config, "sync.title_translation_api_key", "")
    if provider != "openai" or not endpoint:
        return "google", "", "", ""
    return "openai", endpoint, model, api_key


async def _translate_google_raw(
    session: aiohttp.ClientSession, text: str, target_lang: str,
) -> str | None:
    query = urllib.parse.urlencode({
        "client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": text,
    })
    url = f"https://translate.googleapis.com/translate_a/single?{query}"
    async with session.get(url, headers={"User-Agent": _UA}) as resp:
        if resp.status != 200:
            return None
        data = await resp.json(content_type=None)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        return None
    parts = [str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]]
    joined = "".join(parts).strip()
    return joined or None


async def _translate_google(
    session: aiohttp.ClientSession, text: str, target_lang: str,
) -> str | None:
    raw = await _translate_google_raw(session, text, target_lang)
    return normalize_translated_title(raw) or None if raw else None


async def _translate_openai_raw(
    session: aiohttp.ClientSession,
    text: str,
    target_lang: str,
    *,
    endpoint: str,
    model: str,
    api_key: str,
    prompt: str,
    max_tokens: int,
) -> str | None:
    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/v1/chat/completions" if not url.endswith("/v1") else f"{url}/chat/completions"
    headers = {"User-Agent": _UA, "Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {
        "messages": [{"role": "user", "content": f"{prompt}\n{text}"}],
        "temperature": 0.0,
        "max_tokens": max_tokens,
    }
    if model:
        payload["model"] = model
    async with session.post(url, json=payload, headers=headers) as resp:
        if resp.status != 200:
            return None
        data = await resp.json(content_type=None)
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        return None
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    return content.strip() if isinstance(content, str) and content.strip() else None


async def _translate_openai(
    session: aiohttp.ClientSession,
    text: str,
    target_lang: str,
    *,
    endpoint: str,
    model: str,
    api_key: str,
) -> str | None:
    raw = await _translate_openai_raw(
        session, text, target_lang,
        endpoint=endpoint, model=model, api_key=api_key,
        prompt=(
            f"Translate this video game title into natural {target_lang} "
            "for a Steam library. Output ONLY the translated title on one line:"
        ),
        max_tokens=64,
    )
    return normalize_translated_title(raw) or None if raw else None


async def _resolve_english_localization(
    session: aiohttp.ClientSession,
    src: str,
    target_lang: str,
) -> str | None:
    if not target_lang.lower().startswith("en"):
        return None
    localized = await lookup_vndb_title(session, src)
    if localized and not has_foreign_script(localized):
        return localized
    return None


async def _translate_one(
    session: aiohttp.ClientSession,
    src: str,
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> str | None:
    provider, endpoint, model, api_key = settings
    localized = await _resolve_english_localization(session, src, target_lang)
    if localized:
        return localized
    if provider == "openai":
        return await _translate_openai(
            session, src, target_lang,
            endpoint=endpoint, model=model, api_key=api_key,
        )
    return await _translate_google(session, src, target_lang)


async def _fetch_missing_translations(
    missing: list[str],
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> dict[str, str]:
    sem = asyncio.Semaphore(_CONCURRENCY)
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
    results: dict[str, str] = {}

    connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        async def _one(src: str) -> None:
            async with sem:
                try:
                    out = await _translate_one(session, src, target_lang, settings)
                    if out:
                        results[src] = out
                except Exception as exc:
                    logger.warning("[TitleTranslator] skipped %r: %s", src, exc)

        await asyncio.gather(*(_one(text) for text in missing))
    return results


def _restore_original_titles(libraries: dict[str, list[Game]]) -> int:
    changed = 0
    for games in libraries.values():
        for game in games:
            if game.original_title and game.title != game.original_title:
                game.title = game.original_title
                game.original_title = None
                changed += 1
            elif game.original_title:
                game.original_title = None
    return changed


def _apply_translated_title(game: Game, source: str, resolved: str) -> bool:
    if resolved == source:
        changed = game.title != source
        game.title = source
        game.original_title = None
        return changed
    changed = game.title != resolved or game.original_title != source
    game.original_title = source
    game.title = resolved
    return changed


def _preserve_curated_english_title(game: Game, target_lang: str) -> tuple[bool, int]:
    """Keep an already-English store title when ``original_title`` is also set.

    Returns ``(handled, changed_delta)``.
    """
    if target_lang != "en" or not game.original_title:
        return False, 0
    cleaned_current = strip_promo_tags(game.title)
    if not cleaned_current or has_foreign_script(cleaned_current):
        return False, 0
    if cleaned_current != game.title:
        game.title = cleaned_current
        return True, 1
    return True, 0


def _lookup_cached_title(
    cache: dict[str, str],
    provider: str,
    target_lang: str,
    cleaned: str,
) -> str | None:
    if target_lang.lower().startswith("en"):
        loc = cache.get(f"loc:{target_lang}:{cleaned}")
        if not loc:
            return None
        if loc != _LOC_MISS_SENTINEL:
            return loc
    return cache.get(f"{provider}:{target_lang}:{cleaned}")


def _collect_translation_work(
    libraries: dict[str, list[Game]],
    cache: dict[str, str],
    provider: str,
    target_lang: str,
) -> tuple[list[tuple[Game, str, str]], list[str], int]:
    pending: list[tuple[Game, str, str]] = []
    missing: list[str] = []
    seen: set[str] = set()
    changed = 0
    for game in (g for games in libraries.values() for g in games):
        handled, delta = _preserve_curated_english_title(game, target_lang)
        if handled:
            changed += delta
            continue
        source = game.original_title or game.title
        cleaned = strip_promo_tags(source)
        if not has_foreign_script(cleaned):
            changed += int(_apply_translated_title(game, source, cleaned))
            continue
        cached = _lookup_cached_title(cache, provider, target_lang, cleaned)
        if cached:
            changed += int(_apply_translated_title(game, source, cached))
            continue
        pending.append((game, source, cleaned))
        if cleaned not in seen:
            seen.add(cleaned)
            missing.append(cleaned)
    return pending, missing, changed


async def translate_library_titles(
    libraries: dict[str, list[Game]],
    config: Any,
) -> int:
    """Translate foreign-language game titles across *libraries* in place.

    Returns the number of games whose display ``title`` changed.
    """
    target_lang = _target_language(config)
    if target_lang == "original":
        return _restore_original_titles(libraries)

    settings = _translation_settings(config)
    provider = settings[0]
    cache_file = _cache_path(config)
    cache = await asyncio.to_thread(_load_cache, cache_file)
    pending, missing, changed = _collect_translation_work(
        libraries, cache, provider, target_lang,
    )

    if missing:
        fetched = await _fetch_missing_translations(missing, target_lang, settings)
        if fetched:
            for cleaned, translated in fetched.items():
                cache[f"{provider}:{target_lang}:{cleaned}"] = translated
                if target_lang.lower().startswith("en"):
                    cache[f"loc:{target_lang}:{cleaned}"] = _LOC_MISS_SENTINEL
            await asyncio.to_thread(_save_cache, cache_file, cache)
        for game, source, cleaned in pending:
            translated = fetched.get(cleaned) or cleaned
            changed += int(_apply_translated_title(game, source, translated))

    if changed:
        logger.info(
            "[TitleTranslator] updated %d game title(s) for language=%s (provider=%s)",
            changed, target_lang, provider,
        )
    return changed


async def backfill_cached_titles(
    sync_service: Any,
    shortcut_service: Any,
    config: Any,
) -> int:
    """Retroactively translate untranslated foreign titles in ``library_cache``.

    Handles upgrades or prior offline/TLS-failed syncs where titles were saved
    in their original script while ``sync.title_language`` was already set to a
    target language (default ``"en"``). Fast no-op when no foreign titles exist
    or the network is unreachable.
    """
    target_lang = _target_language(config)
    if target_lang == "original":
        return 0
    libraries = getattr(sync_service, "_all_games", None)
    if not isinstance(libraries, dict) or not libraries:
        return 0
    needs_work = any(
        has_foreign_script(g.title) or strip_promo_tags(g.title) != g.title
        for games in libraries.values()
        for g in games
    )
    if not needs_work:
        return 0
    if not await network_reachable("translate.googleapis.com", timeout_seconds=2.0):
        return 0
    updated = await translate_library_titles(libraries, config)
    if updated > 0:
        sync_service._save_library_cache()
        if shortcut_service is not None:
            all_games = [g for games in libraries.values() for g in games]
            await shortcut_service.reconcile(all_games, force=False, sweep=False)
        logger.info(
            "[TitleTranslator] backfilled %d cached title(s) on boot", updated,
        )
    return updated


async def _fetch_metadata_translations(
    missing: list[str],
    target_lang: str,
    settings: tuple[str, str, str, str],
    session: aiohttp.ClientSession | None = None,
) -> dict[str, str]:
    provider, endpoint, model, api_key = settings
    sem = asyncio.Semaphore(_CONCURRENCY)
    results: dict[str, str] = {}

    async def _run_with(client: aiohttp.ClientSession) -> None:
        async def _one(src: str) -> None:
            async with sem:
                try:
                    if provider == "openai":
                        out = await _translate_openai_raw(
                            client, src, target_lang,
                            endpoint=endpoint, model=model, api_key=api_key,
                            prompt=(
                                f"Translate this game metadata text into natural {target_lang}. "
                                "Output ONLY the translation:"
                            ),
                            max_tokens=512,
                        )
                    else:
                        out = await _translate_google_raw(client, src, target_lang)
                    if out:
                        results[src] = out
                except Exception as exc:
                    logger.debug("[TitleTranslator] metadata skip %r: %s", src[:40], exc)

        await asyncio.gather(*(_one(text) for text in missing))

    if session is not None:
        await _run_with(session)
        return results
    connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS),
    ) as client:
        await _run_with(client)
    return results


async def translate_text_fields(
    texts: list[str],
    config: Any,
    *,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, str]:
    """Translate foreign metadata strings (synopses, circles, tags) with caching.

    Returns a mapping ``{original_text: translated_text}``. Returns ``{}`` when
    ``sync.title_language`` is ``"original"``.
    """
    target_lang = _target_language(config)
    if target_lang == "original":
        return {}

    unique = list(dict.fromkeys(t.strip() for t in texts if isinstance(t, str) and has_foreign_script(t.strip())))
    if not unique:
        return {}

    settings = _translation_settings(config)
    provider = settings[0]
    cache_file = _cache_path(config)
    cache = await asyncio.to_thread(_load_cache, cache_file)

    resolved: dict[str, str] = {}
    missing: list[str] = []
    for text in unique:
        cached = cache.get(f"meta:{provider}:{target_lang}:{text}")
        if cached:
            resolved[text] = cached
        else:
            missing.append(text)

    if missing:
        fetched = await _fetch_metadata_translations(
            missing, target_lang, settings, session=session,
        )
        if fetched:
            for src, dst in fetched.items():
                cache[f"meta:{provider}:{target_lang}:{src}"] = dst
                resolved[src] = dst
            await asyncio.to_thread(_save_cache, cache_file, cache)
    return resolved
