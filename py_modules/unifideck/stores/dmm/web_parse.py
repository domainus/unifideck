"""Pure parsers and URL helpers for FANZA / DMM Doujin and DLsoft responses."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

_SIZE_RE = re.compile(r"^([\d.]+)\s*(B|KB|MB|GB|TB)$", re.IGNORECASE)
_DOUJIN_THUMB_RE = re.compile(r"-\d+x\d+(\.[a-z]+)$", re.IGNORECASE)
_DLSOFT_PS_RE = re.compile(r"ps(\.[a-z]+)$", re.IGNORECASE)
_CSRF_RE = re.compile(
    r'<meta\s+name=["\']csrf-token["\'][^>]*content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_JP_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")

_SIZE_UNITS: dict[str, int] = {
    "b": 1,
    "kb": 1024,
    "mb": 1024**2,
    "gb": 1024**3,
    "tb": 1024**4,
}


def parse_size_text(text: str | None) -> int | None:
    """Parse ``'2.93GB'`` / ``'598.13KB'`` into integer bytes, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    match = _SIZE_RE.match(text.strip())
    if not match:
        return None
    try:
        amount = float(match.group(1))
    except ValueError:
        return None
    mult = _SIZE_UNITS.get(match.group(2).lower())
    return round(amount * mult) if mult and amount > 0 else None


def volume_mb_to_bytes(volume: str | float | None) -> int | None:
    """Convert DLsoft ``volume`` (MB string like ``'3399.63'``) into bytes."""
    if volume is None:
        return None
    try:
        mb = float(volume)
    except (TypeError, ValueError):
        return None
    return round(mb * 1024 * 1024) if mb > 0 else None


def parse_jp_date(text: str | None) -> str | None:
    """Convert ``'2026年08月29日'`` into ``'2026-08-29'``."""
    if not isinstance(text, str):
        return None
    match = _JP_DATE_RE.search(text)
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


def large_doujin_cover(url: str | None) -> str:
    """Drop the ``-100x75`` thumbnail suffix to fetch the full cover image."""
    if not isinstance(url, str) or not url.strip():
        return ""
    cleaned = url.strip()
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    return _DOUJIN_THUMB_RE.sub(r"\1", cleaned)


def large_dlsoft_package(url: str | None) -> str:
    """Swap DLsoft ``...ps.jpg`` small cover for ``...pl.jpg`` large cover."""
    if not isinstance(url, str) or not url.strip():
        return ""
    cleaned = url.strip()
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    return _DLSOFT_PS_RE.sub(r"pl\1", cleaned)


def extract_csrf_token(html_text: str) -> str | None:
    """Extract ``<meta name="csrf-token" content="...">`` from DLsoft HTML."""
    match = _CSRF_RE.search(html_text or "")
    return match.group(1).strip() if match else None


def resolve_doujin_urls(download_links: Any) -> list[str]:
    """Extract absolute download URLs from a Doujin detail ``downloadLinks`` field."""
    urls: list[str] = []
    if isinstance(download_links, dict):
        values = list(download_links.values())
    elif isinstance(download_links, list):
        values = list(download_links)
    else:
        return urls
    for raw in values:
        if isinstance(raw, str) and raw.strip():
            urls.append(urljoin("https://www.dmm.co.jp", raw.strip()))
    return urls


def resolve_dlsoft_urls(download: dict[str, Any] | None) -> list[str]:
    """Extract single or split-part absolute download URLs from DLsoft detail."""
    if not isinstance(download, dict):
        return []
    urls: list[str] = []
    single = download.get("singleFileUrl")
    if isinstance(single, str) and single.strip():
        urls.append(urljoin("https://dlsoft.dmm.co.jp", single.strip()))
        return urls
    combined = download.get("combinedFileUrl")
    if isinstance(combined, str) and combined.strip():
        urls.append(urljoin("https://dlsoft.dmm.co.jp", combined.strip()))
    splits = download.get("splitFileUrlArray")
    if isinstance(splits, list):
        for item in splits:
            if isinstance(item, str) and item.strip():
                urls.append(urljoin("https://dlsoft.dmm.co.jp", item.strip()))
    return urls
