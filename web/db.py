"""SQLite storage for the web app's own data (admins, sessions, Kite token, fund data, audit log)."""
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS admins(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  failed_count INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL, created_at REAL NOT NULL, last_seen REAL NOT NULL, ip TEXT, user_agent TEXT);
CREATE TABLE IF NOT EXISTS kite_state(
  state TEXT PRIMARY KEY, admin_id INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kite_token(
  id INTEGER PRIMARY KEY CHECK (id = 1), enc_token BLOB NOT NULL, kite_user_id TEXT NOT NULL,
  trading_day TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS fund_snapshots(
  id INTEGER PRIMARY KEY, as_of TEXT NOT NULL, uploaded_by TEXT NOT NULL, uploaded_at REAL NOT NULL,
  payload_json TEXT NOT NULL, is_current INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, actor TEXT, ip TEXT, event TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS ema_alerts(
  id INTEGER PRIMARY KEY,
  index_id TEXT NOT NULL,
  index_name TEXT NOT NULL,
  category TEXT NOT NULL,
  ema_period INTEGER NOT NULL,
  week_key TEXT NOT NULL,
  direction TEXT NOT NULL,
  crossed INTEGER NOT NULL DEFAULT 0,
  price REAL NOT NULL,
  ema_value REAL NOT NULL,
  prev_week_close REAL NOT NULL,
  prev_week_ema REAL NOT NULL,
  dist_pct REAL NOT NULL,
  triggered_at REAL NOT NULL,
  triggered_iso TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ema_alerts_dedup
  ON ema_alerts(index_id, ema_period, week_key, direction);
"""


class Database:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)

    def execute(self, sql: str, params=()) -> int:
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def insert(self, sql: str, params=()) -> int:
        with self._lock:
            return self._conn.execute(sql, params).lastrowid

    def query(self, sql: str, params=()) -> list:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params=()) -> Optional[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    @contextmanager
    def transaction(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def audit(self, event: str, actor: Optional[str] = None, ip: Optional[str] = None,
              detail: str = "") -> None:
        self.insert("INSERT INTO audit_log(ts, actor, ip, event, detail) VALUES (?,?,?,?,?)",
                    (self.clock(), actor, ip, event, (detail or "")[:500]))

    def recent_audit(self, limit: int = 50) -> list[dict]:
        rows = self.query("SELECT ts, actor, ip, event, detail FROM audit_log ORDER BY id DESC LIMIT ?",
                          (limit,))
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
