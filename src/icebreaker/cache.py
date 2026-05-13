"""SQLite-backed key/value cache with per-entry TTL.

Used to avoid re-paying for API calls (Tavily web search, GitHub API, etc.)
when the same prospect is researched again within the TTL window. Values are
JSON-serialized; only pure-JSON values (dicts, lists, str, int, float, bool,
None) are cacheable. Anything else is silently skipped at set() time.

The cache is best-effort: any exception during get/set is swallowed so that a
broken cache never breaks a real run. Worst case the call is repeated.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any


_DEFAULT_PATH = ".cache/icebreaker.db"


def default_db_path() -> str:
    return os.environ.get("CACHE_DB_PATH") or _DEFAULT_PATH


class Cache:
    def __init__(self, db_path: str | os.PathLike[str] | None = None) -> None:
        self.db_path = str(db_path) if db_path is not None else default_db_path()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS kv ("
                "  key TEXT PRIMARY KEY, "
                "  value TEXT NOT NULL, "
                "  expires_at REAL NOT NULL"
                ")"
            )

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, isolation_level=None)

    def get(self, key: str) -> Any | None:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT value, expires_at FROM kv WHERE key = ?", (key,)
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        value_text, expires_at = row
        if expires_at <= time.time():
            self.delete(key)
            return None
        try:
            return json.loads(value_text)
        except json.JSONDecodeError:
            return None

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        try:
            value_text = json.dumps(value)
        except (TypeError, ValueError):
            return
        expires_at = time.time() + ttl_seconds
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO kv (key, value, expires_at) "
                    "VALUES (?, ?, ?)",
                    (key, value_text, expires_at),
                )
        except sqlite3.Error:
            return

    def delete(self, key: str) -> None:
        try:
            with self._conn() as conn:
                conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        except sqlite3.Error:
            return

    def purge_expired(self) -> int:
        try:
            with self._conn() as conn:
                cur = conn.execute(
                    "DELETE FROM kv WHERE expires_at <= ?", (time.time(),)
                )
                return cur.rowcount or 0
        except sqlite3.Error:
            return 0


_singleton: Cache | None = None


def get_default_cache() -> Cache:
    global _singleton
    if _singleton is None:
        _singleton = Cache()
    return _singleton
