"""core/title_mt_providers.py — Machine translation & LLM provider primitives.

Owns script detection, translated-title normalization, Google Translate and
OpenAI-compatible HTTP calls, and metadata-field translation caching so
:mod:`title_translator` stays focused on library title orchestration.
"""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import Any

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict
from unifideck.core.title_translation_cache import (
    _cache_path,
    _load_cache,
    _save_cache,
)

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_CONCURRENCY = 4
_TIMEOUT_SECONDS = 8.0

# Foreign scripts only (CJK, Kana, Hangul, Cyrillic, Arabic/Hebrew, Devanagari, Thai).
# Deliberately excludes Latin diacritics and trademark/punctuation symbols.
_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af"
    r"\u0400-\u04ff\u0590-\u06ff\u0900-\u097f\u0e00-\u0e7f]"
)

_SMALL_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in",
    "into", "nor", "of", "on", "or", "per", "the", "to", "with",
})
_WS_RE = re.compile(r"\s+")
_TILDE_SPACE_RE = re.compile(r"\s*([~〜])\s*")


def has_foreign_script(text: str) -> bool:
    """Return True when *text* contains non-Latin script characters."""
    return bool(text and _FOREIGN_SCRIPT_RE.search(text))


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

    unique = list(dict.fromkeys(
        t.strip() for t in texts if isinstance(t, str) and has_foreign_script(t.strip())
    ))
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
