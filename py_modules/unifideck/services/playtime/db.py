"""services/playtime/db.py — SQLite persistence for playtime tracking.

Bare ``sqlite3`` wrapper with hand-rolled migrations. Kept in the
plugin runtime (not async) because every call is local-disk and
the dataset stays tiny.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# --- Models ---
@dataclass
class PlaySessionResult:
    id: int
    game_id: int
    started_at: str
    ended_at: str | None
    duration_secs: int | None
    end_reason: str
    title: str
    store: str
    proton_tool: str | None = None
    is_manual: bool = False

@dataclass
class GameStatsResult:
    game_id: int
    title: str
    store: str
    steam_app_id: int | None
    total_secs: int
    total_sessions: int
    avg_session_secs: int
    min_session_secs: int | None
    max_session_secs: int
    first_played_at: str | None
    last_played_at: str | None
    current_streak_days: int
    longest_streak_days: int

@dataclass
class DailyTotal:
    date: str
    total_secs: int
    session_count: int
    games_played: int

# --- Migrations ---
def run_migrations(conn: sqlite3.Connection) -> int:
    """Run schema migrations forward. Returns the version applied."""
    cursor = conn.cursor()
    cursor.execute("PRAGMA user_version")
    # ``fetchone()`` returns Any|None; coerce to int.
    current_version = int(cursor.fetchone()[0])

    if current_version < 1:
        _migrate_to_v1(cursor)
        conn.commit()
        current_version = 1

    if current_version < 2:
        _migrate_to_v2(cursor)
        conn.commit()
        current_version = 2

    if current_version < 3:
        _migrate_to_v3(cursor)
        conn.commit()
        current_version = 3

    return current_version


def _migrate_to_v1(cursor: sqlite3.Cursor) -> None:
    """v1: initial schema — games, play_sessions, daily_stats, game_stats,
    activity_log."""
    cursor.executescript("""
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store TEXT NOT NULL,
                store_game_id TEXT NOT NULL,
                steam_app_id INTEGER,
                real_steam_appid INTEGER,
                title TEXT NOT NULL,
                ownership_type TEXT,
                last_synced_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                UNIQUE(store, store_game_id)
            );
            CREATE INDEX idx_games_steam_app_id ON games(steam_app_id);

            CREATE TABLE IF NOT EXISTS play_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                steam_user_id TEXT,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_secs INTEGER,
                end_reason TEXT NOT NULL,
                proton_tool TEXT,
                is_manual BOOLEAN DEFAULT 0,
                updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE
            );
            CREATE INDEX idx_sessions_game_id ON play_sessions(game_id);
            CREATE INDEX idx_sessions_started ON play_sessions(started_at);

            CREATE TABLE IF NOT EXISTS daily_stats (
                game_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                total_secs INTEGER NOT NULL DEFAULT 0,
                session_count INTEGER NOT NULL DEFAULT 0,
                longest_session_secs INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(game_id, date),
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS game_stats (
                game_id INTEGER PRIMARY KEY,
                total_secs INTEGER NOT NULL DEFAULT 0,
                total_sessions INTEGER NOT NULL DEFAULT 0,
                avg_session_secs INTEGER NOT NULL DEFAULT 0,
                min_session_secs INTEGER,
                max_session_secs INTEGER NOT NULL DEFAULT 0,
                first_played_at TEXT,
                last_played_at TEXT,
                current_streak_days INTEGER NOT NULL DEFAULT 0,
                longest_streak_days INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                game_id INTEGER,
                event_type TEXT NOT NULL,
                details TEXT,
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE SET NULL
            );
        """)
    cursor.execute("PRAGMA user_version = 1")


def _migrate_to_v2(cursor: sqlite3.Cursor) -> None:
    """v2: playtime → store sync (Heroic #1240).

    ``reported_at`` is the per-session watermark: NULL = not yet pushed to the
    store, so the set of unreported sessions IS the offline retry queue. Only
    the sync service ever writes this column. ``store_playtime`` caches the
    store's authoritative total (pulled back) for display.
    """
    cursor.executescript("""
            ALTER TABLE play_sessions ADD COLUMN reported_at TEXT;

            CREATE TABLE IF NOT EXISTS store_playtime (
                game_id INTEGER PRIMARY KEY,
                store_total_secs INTEGER NOT NULL DEFAULT 0,
                fetched_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE
            );
        """)
    cursor.execute("PRAGMA user_version = 2")


def _migrate_to_v3(cursor: sqlite3.Cursor) -> None:
    """v3: cross-device playtime & recently-played snapshots synced via iroh.

    Keyed by ``(device_id, store, store_game_id)`` so remote play history can
    land before a game has ever been launched locally (no ``games`` row yet),
    and so re-pulling a peer's snapshot is idempotent without double-counting.
    """
    cursor.executescript("""
            CREATE TABLE IF NOT EXISTS peer_playtime (
                device_id TEXT NOT NULL,
                store TEXT NOT NULL,
                store_game_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                total_secs INTEGER NOT NULL DEFAULT 0,
                total_sessions INTEGER NOT NULL DEFAULT 0,
                last_played_at TEXT,
                updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                PRIMARY KEY(device_id, store, store_game_id)
            );
            CREATE INDEX IF NOT EXISTS idx_peer_playtime_game
                ON peer_playtime(store, store_game_id);
        """)
    cursor.execute("PRAGMA user_version = 3")

# --- Database ---
class ActivityDatabase:
    def __init__(self, db_path: str) -> None:
        """Initialise paths but defer the connect to ``open()``."""
        self.db_path = db_path
        self.conn: sqlite3.Connection | None = None

    def _require_conn(self) -> sqlite3.Connection:
        """Return the live connection or raise.

        Helper that narrows ``self.conn`` from ``Connection | None``
        to ``Connection`` for mypy strict, with a clear runtime
        error if a caller forgets ``open()``. Without this, every
        method below would need its own ``if self.conn is None``
        guard or a ``# type: ignore`` on every ``self.conn.X`` call.
        """
        if self.conn is None:
            raise RuntimeError(
                "ActivityDatabase used before open() — "
                "call open() before any query/execute/commit.",
            )
        return self.conn

    def open(self) -> int:
        """Open the connection, configure PRAGMAs, run migrations."""
        parent = str(Path(self.db_path).parent)
        if parent:
            Path(parent).mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        return run_migrations(self.conn)

    def close(self) -> None:
        """Close the connection if open. Idempotent (safe to re-call)."""
        if self.conn:
            self.conn.close()
            self.conn = None

    def execute(
        self, sql: str, params: tuple[Any, ...] = (),
    ) -> sqlite3.Cursor:
        """Execute SQL with parameters. Requires ``open()`` first."""
        return self._require_conn().execute(sql, params)

    def query(
        self, sql: str, params: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        """Run a SELECT, return all rows. Requires ``open()`` first."""
        return self._require_conn().execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[Any, ...] = (),
    ) -> sqlite3.Row | None:
        """Run a SELECT, return the first row or None."""
        # Cast through Any because ``fetchone`` is typed as
        # ``Any`` by the stubs; we know it's ``Row | None`` here.
        return self._require_conn().execute(sql, params).fetchone()  # type: ignore[no-any-return]

    def get_or_create_game(
        self, store: str, store_game_id: str, title: str, steam_app_id: int,
    ) -> int:
        """Upsert game record. Returns the game's primary key."""
        row = self.query_one(
            "SELECT id FROM games WHERE store = ? AND store_game_id = ?",
            (store, store_game_id),
        )
        conn = self._require_conn()
        if row:
            self.execute(
                "UPDATE games SET steam_app_id = ? WHERE id = ?",
                (steam_app_id, row["id"]),
            )
            conn.commit()
            # ``row["id"]`` is typed as ``Any`` by sqlite3 stubs.
            return int(row["id"])

        cursor = self.execute(
            "INSERT INTO games (store, store_game_id, steam_app_id, title) "
            "VALUES (?, ?, ?, ?)",
            (store, store_game_id, steam_app_id, title),
        )
        conn.commit()
        # ``lastrowid`` is ``int | None``; ``None`` only when the
        # last execute wasn't INSERT/UPDATE/DELETE, which can't
        # happen here.
        last_id = cursor.lastrowid
        if last_id is None:
            raise RuntimeError(
                "INSERT into games returned no lastrowid — "
                "should not happen on a successful insert.",
            )
        return last_id

    # -- store playtime sync (schema v2) -----------------------------------

    def get_unreported_sessions(
        self,
        stores: tuple[str, ...] = ("gog", "epic"),
        min_secs: int = 5,
    ) -> list[sqlite3.Row]:
        """Finalized sessions not yet pushed to their store, oldest first.

        Joins ``games`` so the caller gets the store + the store-side game id.
        Drives ``PlaytimeSyncService``: the rows ARE the (offline-durable) push
        queue. Only sessions with a known duration above ``min_secs`` qualify.
        """
        if not stores:
            return []
        # ``placeholders`` is only ``?`` marks; the store names are bound
        # parameters — no untrusted text reaches the SQL (S608 false positive).
        placeholders = ",".join("?" for _ in stores)
        sql = (
            "SELECT s.id, s.started_at, s.duration_secs, "  # noqa: S608
            "g.id AS game_db_id, g.store, g.store_game_id "
            "FROM play_sessions s "
            "JOIN games g ON g.id = s.game_id "
            f"WHERE g.store IN ({placeholders}) "
            "AND s.ended_at IS NOT NULL "
            "AND s.duration_secs >= ? "
            "AND s.reported_at IS NULL "
            "ORDER BY s.started_at ASC"
        )
        return self.query(sql, (*stores, min_secs))

    def mark_session_reported(self, session_id: int) -> None:
        """Stamp a session as pushed so it never re-reports."""
        conn = self._require_conn()
        self.execute(
            "UPDATE play_sessions SET reported_at = "
            "strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
            (session_id,),
        )
        conn.commit()

    def upsert_store_playtime(self, game_id: int, store_total_secs: int) -> None:
        """Cache the store's authoritative total (pulled back) for display."""
        conn = self._require_conn()
        self.execute(
            """INSERT INTO store_playtime (game_id, store_total_secs)
               VALUES (?, ?)
               ON CONFLICT(game_id) DO UPDATE SET
                   store_total_secs = excluded.store_total_secs,
                   fetched_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
            (game_id, store_total_secs),
        )
        conn.commit()

    # -- peer playtime sync over iroh (schema v3) --------------------------

    def export_local_playtimes(self) -> dict[str, dict[str, Any]]:
        """Export this device's own ``game_stats`` (never peer rows)."""
        rows = self.query(
            """SELECT g.store, g.store_game_id, g.title,
                      gs.total_secs, gs.total_sessions, gs.last_played_at
               FROM games g
               JOIN game_stats gs ON g.id = gs.game_id
               WHERE gs.total_secs > 0 OR gs.last_played_at IS NOT NULL""",
        )
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            store = str(row["store"] or "").strip()
            game_id = str(row["store_game_id"] or "").strip()
            if not store or not game_id:
                continue
            out[f"{store}:{game_id}"] = {
                "store": store,
                "game_id": game_id,
                "title": str(row["title"] or ""),
                "total_secs": max(0, int(row["total_secs"] or 0)),
                "total_sessions": max(0, int(row["total_sessions"] or 0)),
                "last_played_at": row["last_played_at"],
            }
        return out

    def _load_device_peer_map(
        self, device_id: str,
    ) -> dict[tuple[str, str], tuple[int, int, str | None]]:
        rows = self.query(
            "SELECT store, store_game_id, total_secs, total_sessions, last_played_at "
            "FROM peer_playtime WHERE device_id = ?",
            (device_id,),
        )
        return {
            (str(r["store"]), str(r["store_game_id"])): (
                int(r["total_secs"] or 0),
                int(r["total_sessions"] or 0),
                r["last_played_at"],
            )
            for r in rows
        }

    def upsert_peer_playtimes(
        self,
        device_id: str,
        games: dict[str, dict[str, Any]],
    ) -> list[tuple[str, str]]:
        """Merge a peer device's snapshot monotonically. Returns changed keys."""
        if not device_id or not games:
            return []
        existing = self._load_device_peer_map(device_id)
        changed: list[tuple[str, str]] = []
        for entry in games.values():
            parsed = _normalize_peer_entry(entry)
            if parsed is None:
                continue
            store, game_id, title, secs, sessions, last_str = parsed
            prev = existing.get((store, game_id))
            merged = _merge_peer_tuple(prev, secs, sessions, last_str)
            if prev == merged:
                continue
            self._write_peer_row(device_id, store, game_id, title, merged)
            changed.append((store, game_id))
        if changed:
            self._require_conn().commit()
        return changed

    def _write_peer_row(
        self,
        device_id: str,
        store: str,
        game_id: str,
        title: str,
        merged: tuple[int, int, str | None],
    ) -> None:
        self.execute(
            """INSERT INTO peer_playtime
               (device_id, store, store_game_id, title, total_secs, total_sessions, last_played_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(device_id, store, store_game_id) DO UPDATE SET
                   title = CASE WHEN excluded.title != '' THEN excluded.title ELSE peer_playtime.title END,
                   total_secs = excluded.total_secs,
                   total_sessions = excluded.total_sessions,
                   last_played_at = excluded.last_played_at,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
            (device_id, store, game_id, title, merged[0], merged[1], merged[2]),
        )

    def get_peer_playtime(
        self, store: str, store_game_id: str,
    ) -> tuple[int, int, str | None]:
        """Return ``(sum_secs, sum_sessions, max_last_played)`` across peers."""
        row = self.query_one(
            """SELECT COALESCE(SUM(total_secs), 0) AS total_secs,
                      COALESCE(SUM(total_sessions), 0) AS total_sessions,
                      MAX(last_played_at) AS last_played_at
               FROM peer_playtime
               WHERE store = ? AND store_game_id = ?""",
            (store, store_game_id),
        )
        if not row:
            return (0, 0, None)
        return (
            int(row["total_secs"] or 0),
            int(row["total_sessions"] or 0),
            row["last_played_at"],
        )

    def get_all_peer_playtimes(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Aggregate peer playtime per ``(store, store_game_id)``."""
        rows = self.query(
            """SELECT store, store_game_id,
                      MAX(title) AS title,
                      COALESCE(SUM(total_secs), 0) AS total_secs,
                      COALESCE(SUM(total_sessions), 0) AS total_sessions,
                      MAX(last_played_at) AS last_played_at
               FROM peer_playtime
               GROUP BY store, store_game_id""",
        )
        return {
            (str(r["store"]), str(r["store_game_id"])): {
                "title": str(r["title"] or ""),
                "total_secs": int(r["total_secs"] or 0),
                "total_sessions": int(r["total_sessions"] or 0),
                "last_played_at": r["last_played_at"],
            }
            for r in rows
        }


def newer_iso(a: str | None, b: str | None) -> str | None:
    """Return the chronologically newer ISO-8601 UTC string (or whichever is set)."""
    if not a:
        return b
    if not b:
        return a
    return a if a >= b else b


def _normalize_peer_entry(
    entry: dict[str, Any],
) -> tuple[str, str, str, int, int, str | None] | None:
    store = str(entry.get("store") or "").strip()
    game_id = str(entry.get("game_id") or "").strip()
    if not store or not game_id:
        return None
    secs = max(0, int(entry.get("total_secs") or 0))
    sessions = max(0, int(entry.get("total_sessions") or 0))
    last_played = entry.get("last_played_at")
    last_str = str(last_played) if isinstance(last_played, str) and last_played else None
    if secs <= 0 and not last_str:
        return None
    return store, game_id, str(entry.get("title") or ""), secs, sessions, last_str


def _merge_peer_tuple(
    prev: tuple[int, int, str | None] | None,
    secs: int,
    sessions: int,
    last_str: str | None,
) -> tuple[int, int, str | None]:
    if prev is None:
        return (secs, sessions, last_str)
    return (max(prev[0], secs), max(prev[1], sessions), newer_iso(prev[2], last_str))
