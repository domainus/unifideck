"""Shift-left tests for ShortcutService LastPlayTime preservation and icon sanitization."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from unifideck.services.shortcut.reconcile_helpers import (
    preserve_playtime_and_sanitize_icons,
)

LAUNCHER = "/home/user/.local/share/unifideck/app/bin/unifideck-launcher"


def _make_playtime_db(data_dir: Path, rows: list[tuple[str, str, int, str]]) -> None:
    db_path = data_dir / "playtime.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            store TEXT NOT NULL,
            store_game_id TEXT NOT NULL,
            steam_app_id INTEGER,
            title TEXT NOT NULL
        );
        CREATE TABLE game_stats (
            game_id INTEGER PRIMARY KEY,
            total_secs INTEGER DEFAULT 0,
            last_played_at TEXT
        );
        """
    )
    for store, game_id, app_id, last_played in rows:
        cur = conn.execute(
            "INSERT INTO games (store, store_game_id, steam_app_id, title) VALUES (?, ?, ?, ?)",
            (store, game_id, app_id, f"{store}:{game_id}"),
        )
        conn.execute(
            "INSERT INTO game_stats (game_id, total_secs, last_played_at) VALUES (?, ?, ?)",
            (cur.lastrowid, 49, last_played),
        )
    conn.commit()
    conn.close()


def test_preserves_last_playtime_from_playtime_db_and_disk(tmp_path: Path) -> None:
    """Writing shortcuts.vdf mid-session must never reset LastPlayTime back to 0."""
    signed_appid = -308501525
    unsigned_appid = signed_appid & 0xFFFFFFFF
    _make_playtime_db(
        tmp_path,
        [("dlsite", "RJ115697", unsigned_appid, "2026-12-20T22:56:51.841088Z")],
    )
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()
    local_png = grid_dir / f"{unsigned_appid}_icon.png"
    local_png.write_bytes(b"\x89PNG\r\n\x1a\n")

    shortcuts = {
        "shortcuts": {
            "0": {
                "appid": signed_appid,
                "AppName": "Monmusu Quest Final Chapter",
                "Exe": f'"{LAUNCHER}"',
                "LaunchOptions": "dlsite:RJ115697",
                "icon": "https://img.dlsite.jp/example.jpg",
                "LastPlayTime": 0,
                "tags": {"0": "Unifideck", "1": "dlsite"},
            },
            "1": {
                "appid": -1423540847,
                "AppName": "Disk-Played Game",
                "Exe": f'"{LAUNCHER}"',
                "LaunchOptions": "gog:1549831584",
                "icon": str(grid_dir / "old_icon.ico"),
                "LastPlayTime": 0,
                "tags": {"0": "Unifideck", "1": "gog"},
            },
            "2": {
                "appid": 123456,
                "AppName": "Foreign Shortcut",
                "Exe": '"/usr/bin/firefox"',
                "LaunchOptions": "",
                "icon": "https://foreign.example/icon.ico",
                "LastPlayTime": 0,
                "tags": {},
            },
        }
    }
    disk_shortcuts = {
        "shortcuts": {
            "1": {
                "appid": -1423540847,
                "LastPlayTime": 1765039198,
            }
        }
    }

    preserve_playtime_and_sanitize_icons(
        shortcuts, disk_shortcuts, LAUNCHER, str(tmp_path), grid_dir,
    )

    ours_db = shortcuts["shortcuts"]["0"]
    assert ours_db["LastPlayTime"] == 1797807411
    assert ours_db["icon"] == str(local_png)

    ours_disk = shortcuts["shortcuts"]["1"]
    assert ours_disk["LastPlayTime"] == 1765039198
    assert ours_disk["icon"] == ""

    # Foreign shortcuts are never touched.
    foreign = shortcuts["shortcuts"]["2"]
    assert foreign["icon"] == "https://foreign.example/icon.ico"
    assert foreign["LastPlayTime"] == 0
