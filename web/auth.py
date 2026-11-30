"""Admin accounts, password hashing, server-side sessions, CSRF and login throttling."""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

PASSWORD_MIN_LEN = 12
GENERIC_LOGIN_ERROR = "Invalid username or password (after 5 wrong tries, wait 15 minutes)."
_N, _R, _P, _DKLEN = 2 ** 14, 8, 1, 32
USERNAME_RULE = re.compile(r"^[a-z0-9_.-]{3,32}$")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64),
                            n=int(n), r=int(r), p=int(p), dklen=_DKLEN)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("timing-equaliser-password")


class AuthError(Exception):
    """Login or account operation refused; the message is safe to show to the user."""


@dataclass(frozen=True)
class Session:
    id: str
    admin_id: int
    username: str
    csrf: str


class LoginRateLimiter:
    """At most `limit` attempts per key in a sliding `window` of seconds (in memory)."""

    def __init__(self, limit: int = 10, window: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self.clock()
            for k in list(self._hits):
                q = self._hits[k]
                while q and now - q[0] >= self.window:
                    q.popleft()
                if not q:
                    del self._hits[k]
            hits = self._hits.get(key)
            if hits is not None and len(hits) >= self.limit:
                return False
            if self.limit <= 0:
                return False
            self._hits.setdefault(key, deque()).append(now)
            return True


class AuthService:
    def __init__(self, db, *, absolute_ttl: float = 12 * 3600, idle_ttl: float = 2 * 3600,
                 max_failures: int = 5, lockout_s: float = 15 * 60):
        self.db = db
        self.absolute_ttl, self.idle_ttl = absolute_ttl, idle_ttl
        self.max_failures, self.lockout_s = max_failures, lockout_s

    # ---------- accounts ----------
    @staticmethod
    def _clean_username(username: str) -> str:
        u = (username or "").strip().lower()
        if not USERNAME_RULE.match(u):
            raise AuthError("Username must be 3-32 characters: letters, digits, '.', '_' or '-'")
        return u

    @staticmethod
    def _check_password(password: str) -> None:
        if len(password or "") < PASSWORD_MIN_LEN:
            raise AuthError(f"Password must be at least {PASSWORD_MIN_LEN} characters")

    def create_admin(self, username: str, password: str) -> int:
        u = self._clean_username(username)
        self._check_password(password)
        try:
            return self.db.insert("INSERT INTO admins(username, pw_hash, created_at) VALUES (?,?,?)",
                                  (u, hash_password(password), self.db.clock()))
        except sqlite3.IntegrityError as e:
            raise AuthError(f"Admin '{u}' already exists") from e

    def set_password(self, username: str, password: str) -> None:
        u = self._clean_username(username)
        self._check_password(password)
        row = self.db.query_one("SELECT id FROM admins WHERE username=?", (u,))
        if row is None:
            raise AuthError(f"No admin named '{u}'")
        with self.db.transaction():
            self.db.execute("UPDATE admins SET pw_hash=?, failed_count=0, locked_until=0 WHERE id=?",
                            (hash_password(password), row["id"]))
            self.db.execute("DELETE FROM sessions WHERE admin_id=?", (row["id"],))

    def list_admins(self) -> list[str]:
        return [r["username"] for r in self.db.query("SELECT username FROM admins ORDER BY username")]

    # ---------- login / sessions ----------
    def login(self, username: str, password: str, ip: str = "", user_agent: str = "") -> Session:
        u = (username or "").strip().lower()
        row = self.db.query_one("SELECT * FROM admins WHERE username=?", (u,))
        now = self.db.clock()
        if row is None or row["locked_until"] > now:
            verify_password(password or "", _DUMMY_HASH)  # same time cost as a real check
            raise AuthError(GENERIC_LOGIN_ERROR)
        if not verify_password(password or "", row["pw_hash"]):
            # single atomic statement: SET expressions see the row's current (old) values
            self.db.execute(
                "UPDATE admins SET "
                "failed_count = CASE WHEN failed_count + 1 >= ? THEN 0 ELSE failed_count + 1 END, "
                "locked_until = CASE WHEN failed_count + 1 >= ? THEN ? ELSE locked_until END "
                "WHERE id=?",
                (self.max_failures, self.max_failures, now + self.lockout_s, row["id"]))
            raise AuthError(GENERIC_LOGIN_ERROR)
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.db.transaction():
            self.db.execute("UPDATE admins SET failed_count=0, locked_until=0 WHERE id=?", (row["id"],))
            self.db.execute("INSERT INTO sessions(id, admin_id, csrf, created_at, last_seen, ip, user_agent) "
                            "VALUES (?,?,?,?,?,?,?)",
                            (sid, row["id"], csrf, now, now, ip[:64], (user_agent or "")[:256]))
        return Session(sid, row["id"], row["username"], csrf)

    def get_session(self, sid: Optional[str]) -> Optional[Session]:
        if not sid:
            return None
        row = self.db.query_one(
            "SELECT s.id, s.admin_id, s.csrf, s.created_at, s.last_seen, a.username "
            "FROM sessions s JOIN admins a ON a.id = s.admin_id WHERE s.id=?", (sid,))
        if row is None:
            return None
        now = self.db.clock()
        if now - row["created_at"] > self.absolute_ttl or now - row["last_seen"] > self.idle_ttl:
            self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
            return None
        if now - row["last_seen"] > 60:
            self.db.execute("UPDATE sessions SET last_seen=? WHERE id=?", (now, sid))
        return Session(row["id"], row["admin_id"], row["username"], row["csrf"])

    def logout(self, sid: Optional[str]) -> None:
        if sid:
            self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))

    def cleanup(self) -> int:
        now = self.db.clock()
        return self.db.execute("DELETE FROM sessions WHERE created_at < ? OR last_seen < ?",
                               (now - self.absolute_ttl, now - self.idle_ttl))

    @staticmethod
    def check_csrf(session: Session, header_value: Optional[str]) -> bool:
        return bool(header_value) and hmac.compare_digest(session.csrf.encode(), header_value.encode())
