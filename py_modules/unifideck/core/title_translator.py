"""core/title_translator.py — Foreign game title translation for Steam shortcuts.

Translates non-Latin titles into the target language while preserving
``game.original_title``; authoritative game sources (VNDB, Steam Store,
Wikidata) and standard aliases precede LLM / machine translation fallback.
"""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import TYPE_CHECKING, Any

import aiohttp

from unifideck.core.net.ssl_helpers import network_reachable, ssl_ctx_strict
from unifideck.core.title_external_sources import (
    lookup_steam_title_result,
    lookup_wikidata_title_result,
)
from unifideck.core.title_localization import (
    TitleLookupResult,
    lookup_vndb_title,
    lookup_vndb_title_result,
    split_standardized_prefix,
    standardize_title,
    strip_promo_tags,
)
from unifideck.core.title_mt_providers import (
    _CONCURRENCY,
    _TIMEOUT_SECONDS,
    _target_language,
    _translate_google_raw,
    _translate_openai_raw,
    _translation_settings,
    has_foreign_script,
    normalize_translated_title,
    translate_text_fields,
)
from unifideck.core.title_translation_cache import (
    _cache_path,
    _has_cached_title,
    _load_cache,
    _lookup_cached_title,
    _machine_key,
    _record_title_translation,
    _save_cache,
)

if TYPE_CHECKING:
    from .types import Game

logger = logging.getLogger(__name__)

__all__ = [
    "_target_language",
    "backfill_cached_titles",
    "has_foreign_script",
    "normalize_translated_title",
    "strip_promo_tags",
    "translate_library_titles",
    "translate_text_fields",
]

_DEFAULT_LOOKUP_VNDB = lookup_vndb_title
_LEADING_SEP_RE = re.compile(r"^([\s!\uff01?\uff1f:\uff1a\-\u2013\u2014~〜・/]+)(.*)$")


async def _translate_google(
    session: aiohttp.ClientSession, text: str, target_lang: str,
) -> str | None:
    raw = await _translate_google_raw(session, text, target_lang)
    return normalize_translated_title(raw) or None if raw else None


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
            f"Translate this video game title into its established {target_lang} "
            "title if one is widely known; otherwise translate naturally for a "
            "Steam library. Output ONLY the title on one line:"
        ),
        max_tokens=64,
    )
    return normalize_translated_title(raw) or None if raw else None


def _is_english_lang(target_lang: str) -> bool:
    return target_lang.lower().startswith("en")


async def _resolve_vndb_result(
    session: aiohttp.ClientSession,
    src: str,
    target_lang: str,
) -> TitleLookupResult:
    if lookup_vndb_title is not _DEFAULT_LOOKUP_VNDB:
        localized = (
            await lookup_vndb_title(session, src)
            if _is_english_lang(target_lang)
            else await lookup_vndb_title(session, src, target_lang)
        )
        if localized and not (_is_english_lang(target_lang) and has_foreign_script(localized)):
            return TitleLookupResult(localized, transient_error=False, source="vndb")
        return TitleLookupResult(None, transient_error=False, source="vndb")

    result = await lookup_vndb_title_result(session, src, target_lang)
    if result.title and _is_english_lang(target_lang) and has_foreign_script(result.title):
        return TitleLookupResult(None, transient_error=result.transient_error, source="vndb")
    return result


async def _resolve_established_localization(
    session: aiohttp.ClientSession,
    src: str,
    target_lang: str,
) -> TitleLookupResult:
    vndb = await _resolve_vndb_result(session, src, target_lang)
    if vndb.title and not vndb.canonical_only:
        return TitleLookupResult(standardize_title(vndb.title, target_lang) or vndb.title, source="vndb")

    steam = await lookup_steam_title_result(session, src, target_lang)
    if steam.title:
        return TitleLookupResult(standardize_title(steam.title, target_lang) or steam.title, source="steam")

    wiki = await lookup_wikidata_title_result(session, src, target_lang)
    if wiki.title:
        return TitleLookupResult(standardize_title(wiki.title, target_lang) or wiki.title, source="wikidata")

    if vndb.title:
        return TitleLookupResult(
            standardize_title(vndb.title, target_lang) or vndb.title,
            canonical_only=True,
            source="vndb",
        )
    transient = vndb.transient_error or steam.transient_error or wiki.transient_error
    return TitleLookupResult(None, transient_error=transient)


async def _translate_with_provider(
    session: aiohttp.ClientSession,
    text: str,
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> str | None:
    provider, endpoint, model, api_key = settings
    if provider == "openai":
        return await _translate_openai(
            session, text, target_lang,
            endpoint=endpoint, model=model, api_key=api_key,
        )
    return await _translate_google(session, text, target_lang)


async def _translate_standardized_suffix(
    session: aiohttp.ClientSession,
    prefix: str,
    suffix: str,
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> str | None:
    sep_match = _LEADING_SEP_RE.match(suffix)
    lead = sep_match.group(1) if sep_match else ""
    body = (sep_match.group(2) if sep_match else suffix).strip()
    if not body:
        return prefix
    translated_body = await _translate_with_provider(session, body, target_lang, settings)
    if not translated_body:
        return None
    norm_lead = (
        lead.replace("\uff01", "!")
        .replace("\uff1f", "?")
        .replace("\uff1a", ":")
        .replace("〜", "~")
    )
    if norm_lead and not norm_lead.endswith(" ") and norm_lead[-1] in "!?:":
        norm_lead = f"{norm_lead} "
    elif not norm_lead:
        norm_lead = " "
    return normalize_translated_title(f"{prefix}{norm_lead}{translated_body}")


async def _resolve_title(
    session: aiohttp.ClientSession,
    src: str,
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> tuple[str | None, bool, bool]:
    auth = await _resolve_established_localization(session, src, target_lang)
    if auth.title:
        return auth.title, True, False

    split = split_standardized_prefix(src, target_lang)
    if split is not None:
        candidate = standardize_title(src, target_lang)
        if candidate and candidate != src and not (_is_english_lang(target_lang) and has_foreign_script(candidate)):
            return candidate, True, False
        prefix, suffix = split
        if has_foreign_script(suffix):
            joined = await _translate_standardized_suffix(session, prefix, suffix, target_lang, settings)
            if joined:
                return standardize_title(joined, target_lang) or joined, False, auth.transient_error

    translated = await _translate_with_provider(session, src, target_lang, settings)
    if translated:
        translated = standardize_title(translated, target_lang) or translated
    return translated, False, auth.transient_error


class _FetchedTranslations(dict[str, str]):
    """Translation results tagged with established hits and transient lookup errors."""

    def __init__(self) -> None:
        super().__init__()
        self.established: set[str] = set()
        self.transient_errors: set[str] = set()


async def _fetch_one_title(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    src: str,
    target_lang: str,
    settings: tuple[str, str, str, str],
    results: _FetchedTranslations,
) -> None:
    async with sem:
        try:
            out, established, transient = await _resolve_title(
                session, src, target_lang, settings,
            )
        except Exception as exc:
            logger.warning("[TitleTranslator] skipped %r: %s", src, exc)
            return
    if not out:
        return
    results[src] = out
    if established:
        results.established.add(src)
    elif transient:
        results.transient_errors.add(src)


async def _fetch_missing_translations(
    missing: list[str],
    target_lang: str,
    settings: tuple[str, str, str, str],
) -> dict[str, str]:
    sem = asyncio.Semaphore(_CONCURRENCY)
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
    results = _FetchedTranslations()

    connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        await asyncio.gather(*(
            _fetch_one_title(session, sem, text, target_lang, settings, results)
            for text in missing
        ))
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
    """Keep an already-English store title when ``original_title`` is also set."""
    if target_lang != "en" or not game.original_title:
        return False, 0
    cleaned_current = strip_promo_tags(game.title)
    if not cleaned_current or has_foreign_script(cleaned_current):
        return False, 0
    resolved = standardize_title(cleaned_current, target_lang) or cleaned_current
    if resolved != game.title:
        game.title = resolved
        return True, 1
    return True, 0


def _curated_english_result(
    game: Game,
    cleaned: str,
    cache: dict[str, str],
    provider: str,
    target_lang: str,
) -> tuple[bool, int]:
    if has_foreign_script(cleaned) and (
        not game.original_title
        or _has_cached_title(cache, provider, target_lang, cleaned)
    ):
        return False, 0
    return _preserve_curated_english_title(game, target_lang)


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
        source = game.original_title or game.title
        cleaned = strip_promo_tags(source)
        handled, delta = _curated_english_result(
            game, cleaned, cache, provider, target_lang,
        )
        if handled:
            changed += delta
            continue
        if not has_foreign_script(cleaned):
            resolved = standardize_title(cleaned, target_lang) or cleaned
            changed += int(_apply_translated_title(game, source, resolved))
            continue
        cached = _lookup_cached_title(cache, provider, target_lang, cleaned)
        if cached:
            resolved = standardize_title(cached, target_lang) or cached
            changed += int(_apply_translated_title(game, source, resolved))
            continue
        pending.append((game, source, cleaned))
        if cleaned not in seen:
            seen.add(cleaned)
            missing.append(cleaned)
    return pending, missing, changed


async def _any_localization_host_reachable(settings: tuple[str, str, str, str]) -> bool:
    provider, endpoint, _model, _api_key = settings
    hosts: list[str] = ["api.vndb.org", "store.steampowered.com"]
    if provider == "openai" and endpoint:
        parsed_host = urllib.parse.urlparse(endpoint).hostname
        if parsed_host:
            hosts.append(parsed_host)
    else:
        hosts.append("translate.googleapis.com")
    checks = await asyncio.gather(
        *(network_reachable(host, timeout_seconds=2.0) for host in dict.fromkeys(hosts)),
    )
    return any(checks)


async def _apply_fetched_translations(
    pending: list[tuple[Game, str, str]],
    fetched: dict[str, str],
    cache: dict[str, str],
    cache_file: Any,
    provider: str,
    target_lang: str,
) -> int:
    if fetched:
        established: set[str] = getattr(fetched, "established", set())
        transient_errors: set[str] = getattr(fetched, "transient_errors", set())
        for cleaned, translated in fetched.items():
            _record_title_translation(
                cache, provider, target_lang, cleaned, translated,
                established=cleaned in established,
                transient_error=cleaned in transient_errors,
            )
        await asyncio.to_thread(_save_cache, cache_file, cache)
    changed = 0
    for game, source, cleaned in pending:
        fallback = cache.get(_machine_key(provider, target_lang, cleaned))
        translated = fetched.get(cleaned) or fallback or cleaned
        changed += int(_apply_translated_title(game, source, translated))
    return changed


async def _translate_library_titles_impl(
    libraries: dict[str, list[Game]],
    config: Any,
    *,
    check_network: bool,
) -> int:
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

    if missing and (not check_network or await _any_localization_host_reachable(settings)):
        fetched = await _fetch_missing_translations(missing, target_lang, settings)
        changed += await _apply_fetched_translations(
            pending, fetched, cache, cache_file, provider, target_lang,
        )

    if changed:
        logger.info(
            "[TitleTranslator] updated %d game title(s) for language=%s (provider=%s)",
            changed, target_lang, provider,
        )
    return changed


async def translate_library_titles(
    libraries: dict[str, list[Game]],
    config: Any,
) -> int:
    """Translate foreign-language game titles across *libraries* in place.

    Returns the number of games whose display ``title`` changed.
    """
    return await _translate_library_titles_impl(libraries, config, check_network=False)


async def backfill_cached_titles(
    sync_service: Any,
    shortcut_service: Any,
    config: Any,
) -> int:
    """Retroactively translate untranslated foreign titles in ``library_cache``.

    Handles upgrades or prior offline/TLS-failed syncs where titles were saved
    in their original script while ``sync.title_language`` was already set to a
    target language (default ``"en"``). Local standardizations apply even when
    offline; network fetches check reachability across localization hosts.
    """
    target_lang = _target_language(config)
    if target_lang == "original":
        return 0
    libraries = getattr(sync_service, "_all_games", None)
    if not isinstance(libraries, dict) or not libraries:
        return 0
    needs_work = any(
        has_foreign_script(g.title)
        or strip_promo_tags(g.title) != g.title
        or standardize_title(g.title, target_lang) not in (None, g.title)
        or (g.original_title is not None and has_foreign_script(g.original_title))
        for games in libraries.values()
        for g in games
    )
    if not needs_work:
        return 0
    updated = await _translate_library_titles_impl(libraries, config, check_network=True)
    if updated > 0:
        sync_service._save_library_cache()
        if shortcut_service is not None:
            all_games = [g for games in libraries.values() for g in games]
            await shortcut_service.reconcile(all_games, force=False, sweep=False)
        logger.info(
            "[TitleTranslator] backfilled %d cached title(s) on boot", updated,
        )
    return updated
