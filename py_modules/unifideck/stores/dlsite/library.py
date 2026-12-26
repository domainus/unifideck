"""DLsite library reader — Play v4 catalog overlaid with local install markers."""

from __future__ import annotations

import logging
from typing import Any

from unifideck.core.types import Game
from unifideck.stores.shared.install_markers import (
    JsonMetaCache,
    resolve_marker_install,
)

from .api import (
    GAME_WORK_TYPES,
    DlsiteApiClient,
    normalize_dlsite_url,
    pick_work_title,
)

logger = logging.getLogger(__name__)

STORE_NAME = "dlsite"


def _extract_maker_name(work: dict[str, Any]) -> str:
    maker = work.get("maker")
    if isinstance(maker, dict):
        return pick_work_title(maker.get("name"), "")
    return ""


def _extract_tags(work: dict[str, Any]) -> list[str]:
    tags = work.get("tags")
    if not isinstance(tags, list):
        return []
    out: list[str] = []
    for item in tags:
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                out.append(name.strip())
    return out


def _work_size_bytes(work: dict[str, Any]) -> int | None:
    for key in ("pc_file_size", "content_size", "contents_file_size"):
        val = work.get(key)
        if isinstance(val, int) and val > 0:
            return val
    return None


def dlsite_work_revision(work: dict[str, Any]) -> str:
    """Build a stable revision string from Play v4 update/version/size fields."""
    up_date = str(
        work.get("update_date")
        or work.get("up_date")
        or work.get("upgrade_date")
        or ""
    ).strip()
    version = str(work.get("version") or "").strip()
    size = _work_size_bytes(work) or 0
    if not (up_date or version or size):
        return ""
    return f"{up_date}|{version}|{size}"


def _is_playable_game(work: dict[str, Any]) -> bool:
    work_type = str(work.get("work_type") or "").upper()
    if work_type not in GAME_WORK_TYPES:
        return False
    return work.get("downloadable") is not False


class DlsiteLibraryReader:
    """Fetches owned DLsite games via Play v4 and overlays install state."""

    def __init__(self, api: DlsiteApiClient, installed_loader: Any) -> None:
        self._api = api
        self._installed_loader = installed_loader
        self._meta_cache = JsonMetaCache(
            "dlsite_library_meta.json", log_tag="DlsiteLibrary",
        )

    def get_cached_work(self, work_id: str) -> dict[str, Any] | None:
        """Return cached lightweight metadata (title, size_bytes) for *work_id*."""
        return self._meta_cache.get(work_id)

    async def get_library(self, *, force: bool = False) -> list[Game]:
        """Fetch every owned playable game work and merge local install markers."""
        del force  # Play v4 always reads fresh sales/works for accuracy.
        await self._api.get_content_count(last=0)
        sales = await self._api.get_sales(last=0)

        sales_by_id: dict[str, dict[str, Any]] = {}
        ordered_ids: list[str] = []
        for entry in sales:
            workno = str(entry.get("workno") or "").strip()
            if workno and workno not in sales_by_id:
                sales_by_id[workno] = entry
                ordered_ids.append(workno)

        works = await self._api.get_works(ordered_ids)
        installed_map: dict[str, dict[str, Any]] = self._installed_loader()

        games: list[Game] = []
        fresh_meta: dict[str, dict[str, Any]] = {}
        for work in works:
            if not _is_playable_game(work):
                continue
            workno = str(work.get("workno") or "").strip()
            if not workno:
                continue
            game, meta_entry = self._build_game(
                work, workno, sales_by_id.get(workno), installed_map.get(workno),
            )
            games.append(game)
            fresh_meta[workno] = meta_entry

        self._meta_cache.update_and_save(fresh_meta)

        logger.info(
            "[DlsiteLibrary] Synced %d playable game(s) from %d total works",
            len(games), len(works),
        )
        return games

    @staticmethod
    def _build_game(
        work: dict[str, Any],
        workno: str,
        sale: dict[str, Any] | None,
        marker: dict[str, Any] | None,
    ) -> tuple[Game, dict[str, Any]]:
        title = pick_work_title(work.get("name"), workno)
        raw_images = work.get("images")
        images: dict[str, Any] = raw_images if isinstance(raw_images, dict) else {}
        cover_url = normalize_dlsite_url(images.get("main"))
        thumb_url = normalize_dlsite_url(images.get("thumb"))
        size_bytes = _work_size_bytes(work)
        maker = _extract_maker_name(work)

        is_installed, install_path, exe_path = resolve_marker_install(marker)

        revision = dlsite_work_revision(work)
        meta_entry = {
            "workno": workno,
            "title": title,
            "size_bytes": size_bytes,
            "cover_url": cover_url,
            "thumb_url": thumb_url,
            "revision": revision,
        }
        game = Game(
            app_id=0,
            store=STORE_NAME,
            store_game_id=workno,
            title=title,
            installed=is_installed,
            install_path=install_path,
            exe_path=exe_path,
            size_bytes=size_bytes or 0,
            icon_url=thumb_url or cover_url or None,
            hero_url=cover_url or None,
            metadata={
                "revision": revision,
                "maker": maker,
                "description": pick_work_title(
                    work.get("intro") or work.get("summary") or work.get("description"),
                    "",
                ),
                "work_type": str(work.get("work_type") or ""),
                "age": str(work.get("age") or ""),
                "release_date": work.get("release_date") or work.get("regist_date"),
                "sales_date": (sale or {}).get("sales_date") or work.get("sales_date"),
                "tags": _extract_tags(work),
                "cover_url": cover_url,
                "thumb_url": thumb_url,
            },
        )
        return game, meta_entry
