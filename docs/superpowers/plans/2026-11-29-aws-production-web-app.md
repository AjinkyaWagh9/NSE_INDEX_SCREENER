# Production Web App on AWS — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the prototype `web/server.py` with a secure, single-instance production web app (admin login, one-click Zerodha connect, admin-only fund/AUM side panel, coalesced WebSocket fan-out for ~1,000 viewers) packaged for EC2 + Docker + Caddy.

**Architecture:** One FastAPI process owns the single Kite LiveFeed. Small focused modules under `web/` (settings, db, auth, funds, rows, broadcaster, kite_session, alerts, jobs, deps, routes, app factory). `screener/core` is reused unchanged. State lives in two SQLite files under `DATA_DIR` (`screener.db` bars, `app.db` app data). Front-end is plain HTML + ES modules + one hand-written CSS file (no inline scripts/styles, CSP-friendly).

**Tech Stack:** Python 3.12, FastAPI, uvicorn, kiteconnect, openpyxl, cryptography (Fernet), boto3 (SNS), SQLite, vanilla JS, Docker, Caddy 2.8, GitHub Actions, AWS EC2/ECR/SSM/SNS/CloudWatch.

**Spec:** `docs/superpowers/specs/2026-11-29-aws-production-web-app-design.md`

## Global Constraints

- Work on branch `feat/aws-production` (pushes to `main` auto-deploy the old app to Render — do not merge until Task 12 is done).
- `screener/core/**` must not be modified. The desktop app (`screener/desktop`) must keep working.
- Python 3.12 compatible code (local dev machine has 3.13; avoid 3.13-only features).
- New runtime deps only: `cryptography>=42`, `python-multipart>=0.0.9`, `boto3>=1.34`. Test-only: `httpx>=0.27`.
- Session cookie: name `__Host-sid`, `HttpOnly; Secure; SameSite=Lax; Path=/`, absolute TTL 12 h, idle TTL 2 h.
- CSRF header name: `X-CSRF-Token`. Required on every admin `POST`.
- Password: scrypt n=2^14, r=8, p=1, 16-byte salt, 32-byte key; min length 12. Lockout: 5 failures → 15 min. Login rate limit: 10 attempts / 60 s / IP (in-app).
- Kite OAuth `state`: single use, ≤ 600 s old, bound to `admin_id`. Token stored Fernet-encrypted; trading day boundary 06:00 IST.
- Public API/WS payloads must never contain `etfs` or `index_funds` keys, and AMFI-proxy notes must not name the fund.
- Broadcast interval 1.0 s; per-client queue size 8; full queue → client closed with code 1013.
- Upload limit 5 MB; `.xlsx` verified by `PK\x03\x04` signature.
- HTML files contain no `style="..."` attributes and no inline `<script>` bodies (CSP `script-src 'self'; style-src 'self'`).
- All tests run with: `python3 -m pytest -q -m "not live"` from the repo root. Baseline before this plan: 103 passed.
- Commit after every task with a message ending in:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`

## File Map

| File | Status | Responsibility |
|---|---|---|
| `requirements-web.txt` | create | Server runtime deps |
| `requirements-dev.txt` | create | Web deps + test deps (CI) |
| `requirements.txt` | modify | Desktop + web + tests (local full env) |
| `web/settings.py` | create | Env-based `Settings` |
| `web/db.py` | create | `Database` for `app.db`, audit log |
| `web/auth.py` | create | Password hashing, `AuthService`, `LoginRateLimiter` |
| `web/manage.py` | create | Admin CLI |
| `web/funds.py` | create | Sheet parser, `FundsStore`, diff |
| `web/rows.py` | create | Public row shaping, row builder |
| `web/broadcaster.py` | create | WebSocket fan-out hub |
| `web/fake_feed.py` | create | Synthetic ticks for dev/load test |
| `web/kite_session.py` | create | Zerodha session lifecycle + feed |
| `web/alerts.py` | create | SNS/log alerts with de-dup |
| `web/jobs.py` | create | Background schedule |
| `web/logs.py` | create | Logging setup with token redaction |
| `web/deps.py` | create | `AppState`, FastAPI dependencies |
| `web/routes_public.py` | create | `/`, `/healthz`, `/api/rows`, `/api/status`, `/ws` |
| `web/routes_admin.py` | create | `/admin`, `/api/admin/*`, `/admin/kite/callback` |
| `web/app.py` | create | `create_app()` factory |
| `web/server.py` | rewrite | ASGI entry `app = create_app(Settings.from_env())` |
| `web/static/app.css` | create | All styles |
| `web/static/app.js` | create | Shared theme/status/table/WS module |
| `web/static/public.js` | create | Public page entry |
| `web/static/index.html` | rewrite | Public page |
| `web/static/admin.html` | create | Admin page |
| `web/static/admin.js` | create | Admin logic + side panel |
| `tests/web/**` | create | All web tests |
| `tests/test_web.py` | delete | Replaced by `tests/web/test_api.py` |
| `.dockerignore`, `Dockerfile` | create/rewrite | Image |
| `deploy/docker-compose.yml`, `deploy/Caddyfile`, `deploy/deploy.sh`, `deploy/env.example`, `deploy/RUNBOOK.md` | create | Server deployment |
| `.github/workflows/ci-deploy.yml` | create | Test → build → deploy |
| `tools/ws_load.py` | create | WebSocket load test |
| `tests/e2e/test_smoke.py` | create | Playwright smoke (opt-in) |

---

### Task 1: Branch, dependencies and Settings

**Files:**
- Create: `requirements-web.txt`, `requirements-dev.txt`, `web/settings.py`, `tests/web/__init__.py`, `tests/web/conftest.py`, `tests/web/test_settings.py`
- Modify: `requirements.txt`

**Interfaces:**
- Produces: `web.settings.Settings` (frozen dataclass) with fields `env: str, kite_api_key: str, kite_api_secret: str, kite_allowed_user_ids: frozenset[str], token_enc_key: str, data_dir: Path, public_origin: str, alert_sns_topic_arn: str, aws_region: str, fake_feed: bool, seed_funds_path: Path`; property `is_prod -> bool`; method `user_allowed(user_id: str) -> bool`; method `fernet() -> cryptography.fernet.Fernet`; classmethod `from_env(environ: Mapping[str, str] = os.environ) -> Settings`. `web.settings.SettingsError(RuntimeError)`.
- Produces test fixtures in `tests/web/conftest.py`: `REPO: Path`, `SHEET: Path`, `FakeClock` (callable returning float epoch, `.advance(seconds)`), fixtures `clock`, `db`, `universe`.

- [ ] **Step 1: Create the branch**

```bash
git checkout -b feat/aws-production
```

- [ ] **Step 2: Write requirement files**

`requirements-web.txt`:
```
fastapi>=0.110,<1
uvicorn[standard]>=0.29
websockets>=12.0
kiteconnect>=5.0
pandas>=2.0
requests>=2.31
openpyxl>=3.1
cryptography>=42
python-multipart>=0.0.9
boto3>=1.34
```

`requirements-dev.txt`:
```
-r requirements-web.txt
pytest>=8.0
httpx>=0.27
```

`requirements.txt` (replace whole file):
```
-r requirements-web.txt
pytest>=8.0
httpx>=0.27
PySide6>=6.6
pyinstaller>=6.0
```

Run: `python3 -m pip install -r requirements.txt`
Expected: installs succeed (most are already present).

- [ ] **Step 3: Write the shared test fixtures**

`tests/web/__init__.py`: empty file.

`tests/web/conftest.py`:
```python
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHEET = REPO / "data" / "ETF_Index_Shortlist.xlsx"


class FakeClock:
    """Epoch-seconds clock that tests move by hand."""

    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def db(tmp_path, clock):
    from web.db import Database
    d = Database(tmp_path / "app.db", clock=clock)
    yield d
    d.close()


@pytest.fixture(scope="session")
def universe():
    from screener.core.universe import load_universe
    return load_universe()
```

Note: the `db` fixture needs `web/db.py` (Task 2). Tests in this task don't use it.

- [ ] **Step 4: Write the failing tests**

`tests/web/test_settings.py`:
```python
import pytest
from cryptography.fernet import Fernet

from web.settings import Settings, SettingsError

PROD = {
    "ENV": "prod",
    "KITE_API_KEY": "key",
    "KITE_API_SECRET": "secret",
    "KITE_ALLOWED_USER_IDS": "ab1234, CD5678",
    "TOKEN_ENC_KEY": Fernet.generate_key().decode(),
    "PUBLIC_ORIGIN": "https://indices.example.com/",
    "DATA_DIR": "/data",
}


def test_dev_defaults():
    s = Settings.from_env({})
    assert s.env == "dev" and not s.is_prod
    assert s.public_origin == "http://localhost:8000"
    assert s.kite_allowed_user_ids == frozenset()
    assert s.fake_feed is False


def test_prod_parses_and_normalises():
    s = Settings.from_env(PROD)
    assert s.is_prod
    assert s.kite_allowed_user_ids == frozenset({"AB1234", "CD5678"})
    assert s.public_origin == "https://indices.example.com"
    assert str(s.data_dir) == "/data"


def test_prod_missing_values_are_listed():
    env = {k: v for k, v in PROD.items() if k not in ("KITE_API_SECRET", "TOKEN_ENC_KEY")}
    with pytest.raises(SettingsError) as e:
        Settings.from_env(env)
    assert "KITE_API_SECRET" in str(e.value) and "TOKEN_ENC_KEY" in str(e.value)


def test_prod_requires_https_origin():
    with pytest.raises(SettingsError, match="https"):
        Settings.from_env({**PROD, "PUBLIC_ORIGIN": "http://indices.example.com"})


def test_prod_rejects_fake_feed():
    with pytest.raises(SettingsError, match="FAKE_FEED"):
        Settings.from_env({**PROD, "FAKE_FEED": "1"})


def test_invalid_fernet_key_rejected():
    with pytest.raises(SettingsError, match="TOKEN_ENC_KEY"):
        Settings.from_env({"TOKEN_ENC_KEY": "not-a-key"})


def test_user_allowed():
    prod = Settings.from_env(PROD)
    assert prod.user_allowed("ab1234") and not prod.user_allowed("ZZ0000")
    dev = Settings.from_env({})
    assert dev.user_allowed("ANYONE")  # dev with empty allowlist allows any account
    dev_with_list = Settings.from_env({"KITE_ALLOWED_USER_IDS": "AB1234"})
    assert not dev_with_list.user_allowed("X")


def test_fernet_round_trip():
    s = Settings.from_env(PROD)
    f = s.fernet()
    assert f.decrypt(f.encrypt(b"tok")) == b"tok"
```

- [ ] **Step 5: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_settings.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.settings'`.

- [ ] **Step 6: Implement `web/settings.py`**

```python
"""Runtime configuration for the web app, read once from environment variables."""
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from cryptography.fernet import Fernet


class SettingsError(RuntimeError):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    env: str
    kite_api_key: str
    kite_api_secret: str
    kite_allowed_user_ids: frozenset
    token_enc_key: str
    data_dir: Path
    public_origin: str
    alert_sns_topic_arn: str
    aws_region: str
    fake_feed: bool
    seed_funds_path: Path

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def user_allowed(self, user_id: str) -> bool:
        """Zerodha accounts allowed to become the data source. Dev with an empty list allows any."""
        if not self.kite_allowed_user_ids:
            return not self.is_prod
        return (user_id or "").strip().upper() in self.kite_allowed_user_ids

    def fernet(self) -> Fernet:
        """Cipher for the stored Kite token. Dev without a key gets a throwaway key per call."""
        key = self.token_enc_key.encode() if self.token_enc_key else Fernet.generate_key()
        return Fernet(key)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Settings":
        def get(name: str, default: str = "") -> str:
            return (environ.get(name) or default).strip()

        env = get("ENV", "dev")
        if env not in ("dev", "prod"):
            raise SettingsError("ENV must be 'dev' or 'prod'")
        s = cls(
            env=env,
            kite_api_key=get("KITE_API_KEY"),
            kite_api_secret=get("KITE_API_SECRET"),
            kite_allowed_user_ids=frozenset(
                u.strip().upper() for u in get("KITE_ALLOWED_USER_IDS").split(",") if u.strip()),
            token_enc_key=get("TOKEN_ENC_KEY"),
            data_dir=Path(get("DATA_DIR", "./.devdata")),
            public_origin=get("PUBLIC_ORIGIN", "http://localhost:8000").rstrip("/"),
            alert_sns_topic_arn=get("ALERT_SNS_TOPIC_ARN"),
            aws_region=get("AWS_REGION", "ap-south-1"),
            fake_feed=get("FAKE_FEED") == "1",
            seed_funds_path=Path(get("SEED_FUNDS_PATH", "data/ETF_Index_Shortlist.xlsx")),
        )
        if s.token_enc_key:
            try:
                Fernet(s.token_enc_key.encode())
            except (ValueError, TypeError) as e:
                raise SettingsError("TOKEN_ENC_KEY is not a valid Fernet key "
                                    "(generate one with: python -m web.manage gen-key)") from e
        if s.is_prod:
            required = (("KITE_API_KEY", s.kite_api_key), ("KITE_API_SECRET", s.kite_api_secret),
                        ("KITE_ALLOWED_USER_IDS", s.kite_allowed_user_ids),
                        ("TOKEN_ENC_KEY", s.token_enc_key), ("PUBLIC_ORIGIN", get("PUBLIC_ORIGIN")))
            missing = [name for name, value in required if not value]
            if missing:
                raise SettingsError("Missing required settings: " + ", ".join(missing))
            if not s.public_origin.startswith("https://"):
                raise SettingsError("PUBLIC_ORIGIN must start with https:// in prod")
            if s.fake_feed:
                raise SettingsError("FAKE_FEED is not allowed in prod")
        return s
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `python3 -m pytest tests/web/test_settings.py -q`
Expected: `8 passed`.

- [ ] **Step 8: Commit**

```bash
git add requirements*.txt web/settings.py tests/web/
git commit -m "feat(web): env-based Settings and split requirements

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: App database, admin auth and admin CLI

**Files:**
- Create: `web/db.py`, `web/auth.py`, `web/manage.py`, `tests/web/test_db_auth.py`, `tests/web/test_manage.py`

**Interfaces:**
- Consumes: `Settings.from_env`, `Settings.data_dir` (Task 1).
- Produces:
  - `web.db.Database(path: Path, clock: Callable[[], float] = time.time)` with `.clock`, `execute(sql, params=()) -> int` (rowcount), `insert(sql, params=()) -> int` (lastrowid), `query(sql, params=()) -> list[sqlite3.Row]`, `query_one(sql, params=()) -> Optional[sqlite3.Row]`, `transaction()` (context manager), `audit(event: str, actor: Optional[str] = None, ip: Optional[str] = None, detail: str = "") -> None`, `recent_audit(limit: int = 50) -> list[dict]` (keys `ts, actor, ip, event, detail`, newest first), `close()`.
  - Tables: `admins, sessions, kite_state, kite_token, fund_snapshots, audit_log` (schema below).
  - `web.auth`: `PASSWORD_MIN_LEN = 12`, `GENERIC_LOGIN_ERROR`, `hash_password(str) -> str`, `verify_password(str, str) -> bool`, `AuthError(Exception)`, `Session(id: str, admin_id: int, username: str, csrf: str)` frozen dataclass, `AuthService(db, *, absolute_ttl=43200, idle_ttl=7200, max_failures=5, lockout_s=900)` with `create_admin(username, password) -> int`, `set_password(username, password) -> None`, `list_admins() -> list[str]`, `login(username, password, ip="", user_agent="") -> Session`, `get_session(sid: Optional[str]) -> Optional[Session]`, `logout(sid) -> None`, `cleanup() -> int`, staticmethod `check_csrf(session: Session, header_value: Optional[str]) -> bool`; `LoginRateLimiter(limit=10, window=60.0, clock=time.monotonic)` with `allow(key: str) -> bool`.
  - `web.manage.main(argv=None, *, prompt=_prompt_password, out=print) -> int`.

- [ ] **Step 1: Write the failing tests**

`tests/web/test_db_auth.py`:
```python
import pytest

from web.auth import (GENERIC_LOGIN_ERROR, AuthError, AuthService, LoginRateLimiter, hash_password,
                      verify_password)

PW = "correct horse battery"


def test_hash_and_verify():
    h = hash_password(PW)
    assert h.startswith("scrypt$16384$8$1$")
    assert verify_password(PW, h)
    assert not verify_password("wrong password!!", h)
    assert not verify_password(PW, "garbage")


def test_audit_log_newest_first(db, clock):
    db.audit("a", actor="x", ip="1.1.1.1", detail="first")
    clock.advance(1)
    db.audit("b")
    rows = db.recent_audit(10)
    assert [r["event"] for r in rows] == ["b", "a"]
    assert rows[1]["actor"] == "x" and rows[1]["detail"] == "first"


def test_create_admin_validation(db):
    auth = AuthService(db)
    with pytest.raises(AuthError, match="12"):
        auth.create_admin("alice", "short")
    with pytest.raises(AuthError, match="Username"):
        auth.create_admin("a b", PW)
    auth.create_admin("Alice", PW)
    with pytest.raises(AuthError, match="exists"):
        auth.create_admin("alice", PW)
    assert auth.list_admins() == ["alice"]


def test_login_success_and_session(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("ALICE", PW, ip="1.2.3.4", user_agent="ua")
    assert s.username == "alice" and len(s.id) > 30 and len(s.csrf) > 30
    assert auth.get_session(s.id) == s
    assert auth.get_session("nope") is None
    assert auth.get_session(None) is None


def test_login_wrong_password_and_unknown_user(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    with pytest.raises(AuthError) as e:
        auth.login("alice", "wrong password!!")
    assert str(e.value) == GENERIC_LOGIN_ERROR
    with pytest.raises(AuthError) as e:
        auth.login("bob", PW)
    assert str(e.value) == GENERIC_LOGIN_ERROR


def test_lockout_after_five_failures(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    for _ in range(5):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    with pytest.raises(AuthError):
        auth.login("alice", PW)          # locked even with the right password
    clock.advance(15 * 60 + 1)
    assert auth.login("alice", PW).username == "alice"


def test_success_resets_failure_count(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    for _ in range(4):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    auth.login("alice", PW)
    for _ in range(4):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    assert auth.login("alice", PW)  # still not locked


def test_idle_and_absolute_expiry(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    clock.advance(2 * 3600 + 1)
    assert auth.get_session(s.id) is None          # idle
    s = auth.login("alice", PW)
    for _ in range(13):                            # keep active every hour
        clock.advance(3600)
        got = auth.get_session(s.id)
    assert got is None                             # absolute 12 h


def test_logout_and_set_password_kill_sessions(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    auth.logout(s.id)
    assert auth.get_session(s.id) is None
    s = auth.login("alice", PW)
    auth.set_password("alice", "another long password")
    assert auth.get_session(s.id) is None
    assert auth.login("alice", "another long password")


def test_cleanup_removes_expired(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    auth.login("alice", PW)
    clock.advance(3 * 3600)
    assert auth.cleanup() == 1


def test_check_csrf(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    assert AuthService.check_csrf(s, s.csrf)
    assert not AuthService.check_csrf(s, "x")
    assert not AuthService.check_csrf(s, None)


def test_rate_limiter():
    t = [0.0]
    rl = LoginRateLimiter(limit=3, window=60, clock=lambda: t[0])
    assert all(rl.allow("ip") for _ in range(3))
    assert not rl.allow("ip")
    assert rl.allow("other")
    t[0] = 61
    assert rl.allow("ip")
```

`tests/web/test_manage.py`:
```python
from cryptography.fernet import Fernet

from web.manage import main


def test_create_and_list_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    out = []
    assert main(["create-admin", "Bob"], prompt=lambda: "a very long password", out=out.append) == 0
    assert out == ["Created admin 'bob'"]
    out.clear()
    assert main(["list-admins"], out=out.append) == 0
    assert out == ["bob"]


def test_create_admin_error_returns_1(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    out = []
    assert main(["create-admin", "bob"], prompt=lambda: "short", out=out.append) == 1
    assert out[0].startswith("Error:")


def test_reset_password(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    main(["create-admin", "bob"], prompt=lambda: "a very long password", out=lambda s: None)
    out = []
    assert main(["reset-password", "bob"], prompt=lambda: "another long password", out=out.append) == 0
    assert out == ["Password reset for 'bob'"]


def test_gen_key():
    out = []
    assert main(["gen-key"], out=out.append) == 0
    Fernet(out[0].encode())  # valid key
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_db_auth.py tests/web/test_manage.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.db'` / `'web.auth'`.

- [ ] **Step 3: Implement `web/db.py`**

```python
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
```

- [ ] **Step 4: Implement `web/auth.py`**

```python
"""Admin accounts, password hashing, server-side sessions, CSRF and login throttling."""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable, Optional

PASSWORD_MIN_LEN = 12
GENERIC_LOGIN_ERROR = "Invalid username or password (after 5 wrong tries, wait 15 minutes)."
_N, _R, _P, _DKLEN = 2 ** 14, 8, 1, 32
_USERNAME = re.compile(r"^[a-z0-9_.-]{3,32}$")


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
        self._hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = self.clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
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
        if not _USERNAME.match(u):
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
            failed = row["failed_count"] + 1
            locked_until = now + self.lockout_s if failed >= self.max_failures else 0
            self.db.execute("UPDATE admins SET failed_count=?, locked_until=? WHERE id=?",
                            (0 if locked_until else failed, locked_until, row["id"]))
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
        return bool(header_value) and hmac.compare_digest(session.csrf, header_value)
```

- [ ] **Step 5: Implement `web/manage.py`**

```python
"""Admin command line, run on the server:

    python -m web.manage create-admin <username>
    python -m web.manage reset-password <username>
    python -m web.manage list-admins
    python -m web.manage gen-key          # prints a new TOKEN_ENC_KEY
"""
import argparse
import getpass
import sys

from cryptography.fernet import Fernet

from web.auth import AuthError, AuthService
from web.db import Database
from web.settings import Settings


def _prompt_password() -> str:
    pw = getpass.getpass("New password (min 12 characters): ")
    if pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match")
    return pw


def main(argv=None, *, prompt=_prompt_password, out=print) -> int:
    parser = argparse.ArgumentParser(prog="python -m web.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("create-admin", "reset-password"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list-admins")
    sub.add_parser("gen-key")
    args = parser.parse_args(argv)

    if args.cmd == "gen-key":
        out(Fernet.generate_key().decode())
        return 0

    settings = Settings.from_env()
    db = Database(settings.data_dir / "app.db")
    auth = AuthService(db)
    try:
        if args.cmd == "create-admin":
            auth.create_admin(args.username, prompt())
            out(f"Created admin '{args.username.strip().lower()}'")
        elif args.cmd == "reset-password":
            auth.set_password(args.username, prompt())
            out(f"Password reset for '{args.username.strip().lower()}'")
        else:
            for name in auth.list_admins():
                out(name)
    except AuthError as e:
        out(f"Error: {e}")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `python3 -m pytest tests/web -q`
Expected: all pass (`8 + 12 + 4 = 24 passed`).

- [ ] **Step 7: Commit**

```bash
git add web/db.py web/auth.py web/manage.py tests/web/test_db_auth.py tests/web/test_manage.py
git commit -m "feat(web): app database, admin auth with lockout and sessions, admin CLI

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Fund (AUM) sheet parser and store

**Files:**
- Create: `web/funds.py`, `tests/web/test_funds.py`

**Interfaces:**
- Consumes: `Database` (Task 2), `screener.core.universe.IndexInfo` (fields `id`, `display_name`).
- Produces: `web.funds`: `MAX_UPLOAD_BYTES = 5 * 1024 * 1024`, `Fund(rank: int, name: str, aum_cr: float)`, `IndexFunds(etfs: tuple[Fund, ...], index_funds: tuple[Fund, ...], proxy_note: Optional[str] = None)`, `FundSnapshot(as_of: str, indices: dict[str, IndexFunds], warnings: list[str])` with `to_payload() -> dict`, `classmethod from_payload(dict)`, `fund_count() -> int`; `SheetError(Exception)` with `.errors: list[str]`; `parse_sheet(data: bytes, universe: list[IndexInfo]) -> FundSnapshot`; `diff_snapshots(old: Optional[FundSnapshot], new: FundSnapshot) -> list[str]`; `FundsStore(db)` with `current() -> Optional[FundSnapshot]`, `save(snapshot, uploaded_by: str) -> None`, `has_previous() -> bool`, `rollback() -> bool`, `seed_if_empty(path: Path, universe) -> bool`.
- Payload JSON shape: `{"as_of": str, "indices": {id: {"etfs": [{"rank","name","aum_cr"}], "index_funds": [...], "proxy_note": str|null}}}`.

- [ ] **Step 1: Write the failing tests**

`tests/web/test_funds.py`:
```python
import io

import openpyxl
import pytest

from tests.web.conftest import SHEET
from web.funds import (Fund, FundSnapshot, FundsStore, SheetError, diff_snapshots, parse_sheet)


def _edited(edit) -> bytes:
    """Copy of the real sheet with `edit(worksheet)` applied."""
    wb = openpyxl.load_workbook(SHEET)
    edit(wb["Index Returns"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parses_real_sheet(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    assert snap.as_of == "31 Oct 2026"
    assert len(snap.indices) == 130
    n50 = snap.indices["NIFTY 50"]
    assert n50.etfs[0] == Fund(1, "SBI Nifty 50 ETF", 203017.0)
    assert n50.index_funds[2] == Fund(3, "Navi Nifty 50 Index Fund", 4055.0)
    assert snap.warnings == []
    assert snap.fund_count() == 315
    proxies = [v for v in snap.indices.values() if v.proxy_note]
    assert proxies and all(p.proxy_note.startswith("Proxy:") for p in proxies)


def test_empty_fund_cell_is_empty_list(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    microcap = next(ix for ix, i in ((u.id, u) for u in universe) if i.display_name == "Nifty Microcap 250")
    assert snap.indices[microcap].etfs == ()


def test_unknown_index(universe):
    data = _edited(lambda ws: ws.__setitem__("B5", "Nifty Bnak"))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert any("Row 5" in m and "Nifty Bnak" in m for m in e.value.errors)


def test_bad_fund_line(universe):
    data = _edited(lambda ws: ws.__setitem__("C5", "1. SBI Nifty 50 ETF 203017"))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert any(m.startswith("Row 5, Largest ETFs") for m in e.value.errors)


def test_duplicate_index(universe):
    data = _edited(lambda ws: ws.__setitem__("B6", "Nifty 50"))
    with pytest.raises(SheetError, match="twice"):
        parse_sheet(data, universe)


def test_missing_header(universe):
    data = _edited(lambda ws: ws.__setitem__("C4", "ETFs"))
    with pytest.raises(SheetError, match="Header row not found"):
        parse_sheet(data, universe)


def test_missing_tab(universe):
    def rename(ws):
        ws.title = "Other"
    with pytest.raises(SheetError, match="No tab named"):
        parse_sheet(_edited(rename), universe)


def test_not_xlsx_and_too_large(universe):
    with pytest.raises(SheetError, match="Not an .xlsx"):
        parse_sheet(b"hello", universe)
    with pytest.raises(SheetError, match="5 MB"):
        parse_sheet(b"PK\x03\x04" + b"0" * (5 * 1024 * 1024), universe)
    with pytest.raises(SheetError, match="Could not open"):
        parse_sheet(b"PK\x03\x04garbage", universe)


def test_missing_rows_warn(universe):
    snap = parse_sheet(_edited(lambda ws: ws.delete_rows(6)), universe)
    assert len(snap.indices) == 129
    assert snap.warnings and "1 indices not in the sheet" in snap.warnings[0]


def test_payload_round_trip(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    back = FundSnapshot.from_payload(snap.to_payload())
    assert back.as_of == snap.as_of and back.indices == snap.indices


def test_store_save_rollback(db, universe):
    store = FundsStore(db)
    assert store.current() is None and not store.has_previous() and not store.rollback()
    a = parse_sheet(SHEET.read_bytes(), universe)
    store.save(a, "alice")
    assert store.current().as_of == "31 Oct 2026" and not store.has_previous()
    b = FundSnapshot("30 Nov 2026", dict(a.indices), [])
    store.save(b, "alice")
    assert store.current().as_of == "30 Nov 2026" and store.has_previous()
    c = FundSnapshot("31 Dec 2026", dict(a.indices), [])
    store.save(c, "alice")
    assert db.query_one("SELECT COUNT(*) AS n FROM fund_snapshots")["n"] == 2   # keeps 2
    assert store.rollback()
    assert store.current().as_of == "30 Nov 2026" and not store.has_previous()
    assert FundsStore(db).current().as_of == "30 Nov 2026"   # persisted


def test_seed_if_empty(db, universe, tmp_path):
    store = FundsStore(db)
    assert not store.seed_if_empty(tmp_path / "missing.xlsx", universe)
    assert store.seed_if_empty(SHEET, universe)
    assert not store.seed_if_empty(SHEET, universe)  # already has data


def test_diff(universe):
    a = parse_sheet(SHEET.read_bytes(), universe)
    assert diff_snapshots(None, a) == ["First upload"]
    changed = dict(a.indices)
    del changed["NIFTY 50"]
    b = FundSnapshot("30 Nov 2026", changed, [])
    d = diff_snapshots(a, b)
    assert "Data date: 31 Oct 2026 → 30 Nov 2026" in d
    assert "1 indices removed" in d
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_funds.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.funds'`.

- [ ] **Step 3: Implement `web/funds.py`**

```python
"""Largest ETFs / index funds by AUM for each index (admin-only data), parsed from the
'Index Returns' tab of ETF_Index_Shortlist.xlsx."""
import io
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import openpyxl

SHEET_NAME = "Index Returns"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ERRORS = 50
HEADERS = ("Category", "Index", "Largest ETFs (AUM)", "Largest Index Funds (AUM)", "Data as of")
_FUND_LINE = re.compile(r"^(\d+)\.\s+(.+?)\s+\(₹([\d,]+(?:\.\d+)?)\s*cr\)$")
_EMPTY = {"", "—", "-"}


@dataclass(frozen=True)
class Fund:
    rank: int
    name: str
    aum_cr: float


@dataclass(frozen=True)
class IndexFunds:
    etfs: tuple
    index_funds: tuple
    proxy_note: Optional[str] = None


@dataclass
class FundSnapshot:
    as_of: str
    indices: dict
    warnings: list = field(default_factory=list)

    def fund_count(self) -> int:
        return sum(len(v.etfs) + len(v.index_funds) for v in self.indices.values())

    def to_payload(self) -> dict:
        return {"as_of": self.as_of, "indices": {
            ix: {"etfs": [asdict(f) for f in v.etfs], "index_funds": [asdict(f) for f in v.index_funds],
                 "proxy_note": v.proxy_note}
            for ix, v in self.indices.items()}}

    @classmethod
    def from_payload(cls, payload: dict) -> "FundSnapshot":
        indices = {
            ix: IndexFunds(tuple(Fund(**f) for f in v["etfs"]), tuple(Fund(**f) for f in v["index_funds"]),
                           v.get("proxy_note"))
            for ix, v in payload["indices"].items()}
        return cls(payload["as_of"], indices, [])


class SheetError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:3]))
        self.errors = list(errors)


def _parse_funds(cell, row_no: int, label: str, errors: list[str]) -> tuple:
    funds = []
    for line in str(cell or "").splitlines():
        line = line.strip()
        if line in _EMPTY:
            continue
        m = _FUND_LINE.match(line)
        if not m:
            errors.append(f"Row {row_no}, {label}: can't read '{line[:80]}' "
                          f"(expected like '1. Fund name (₹1,234 cr)')")
            continue
        funds.append(Fund(int(m.group(1)), m.group(2).strip(), float(m.group(3).replace(",", ""))))
    return tuple(funds)


def parse_sheet(data: bytes, universe) -> FundSnapshot:
    if len(data) > MAX_UPLOAD_BYTES:
        raise SheetError(["File is larger than 5 MB"])
    if not data.startswith(b"PK\x03\x04"):
        raise SheetError(["Not an .xlsx file"])
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - any parse failure is a user error here
        raise SheetError(["Could not open the file as an Excel workbook"]) from e
    try:
        if SHEET_NAME not in wb.sheetnames:
            raise SheetError([f"No tab named '{SHEET_NAME}'"])
        rows = list(wb[SHEET_NAME].iter_rows(values_only=True))
    finally:
        wb.close()

    header_idx, col = None, {}
    for i, r in enumerate(rows[:20]):
        cells = [str(c).strip() if c is not None else "" for c in r]
        if all(h in cells for h in HEADERS):
            header_idx, col = i, {h: cells.index(h) for h in HEADERS}
            break
    if header_idx is None:
        raise SheetError(["Header row not found; expected columns: " + ", ".join(HEADERS)])

    by_name = {i.display_name: i.id for i in universe}
    errors: list[str] = []
    indices: dict[str, IndexFunds] = {}
    dates: Counter = Counter()
    for row_no, r in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        def cell(h):
            return r[col[h]] if col[h] < len(r) else None
        name = str(cell("Index") or "").strip()
        if not name:
            continue
        ix = by_name.get(name)
        if ix is None:
            errors.append(f"Row {row_no}: index '{name}' is not one of the app's indices")
        elif ix in indices:
            errors.append(f"Row {row_no}: index '{name}' appears twice")
        else:
            etfs = _parse_funds(cell("Largest ETFs (AUM)"), row_no, "Largest ETFs", errors)
            funds = _parse_funds(cell("Largest Index Funds (AUM)"), row_no, "Largest Index Funds", errors)
            lines = [ln.strip() for ln in str(cell("Data as of") or "").splitlines() if ln.strip()]
            if lines:
                dates[lines[0]] += 1
            proxy = next((ln for ln in lines[1:] if ln.startswith("Proxy:")), None)
            indices[ix] = IndexFunds(etfs, funds, proxy)
        if len(errors) >= MAX_ERRORS:
            break
    if errors:
        raise SheetError(errors[:MAX_ERRORS])
    if not indices:
        raise SheetError(["No index rows found under the header"])

    missing = [i.display_name for i in universe if i.id not in indices]
    warnings = []
    if missing:
        more = "…" if len(missing) > 10 else ""
        warnings.append(f"{len(missing)} indices not in the sheet: {', '.join(missing[:10])}{more}")
    as_of = dates.most_common(1)[0][0] if dates else "unknown date"
    return FundSnapshot(as_of, indices, warnings)


def diff_snapshots(old: Optional[FundSnapshot], new: FundSnapshot) -> list[str]:
    if old is None:
        return ["First upload"]
    changes = []
    if old.as_of != new.as_of:
        changes.append(f"Data date: {old.as_of} → {new.as_of}")
    common = set(old.indices) & set(new.indices)
    changed = sum(1 for ix in common if old.indices[ix] != new.indices[ix])
    changes.append(f"{changed} indices have different funds or AUM")
    added, removed = set(new.indices) - set(old.indices), set(old.indices) - set(new.indices)
    if added:
        changes.append(f"{len(added)} indices added")
    if removed:
        changes.append(f"{len(removed)} indices removed")
    return changes


class FundsStore:
    """Current + one previous snapshot in app.db; the current one is cached in memory."""

    def __init__(self, db):
        self._db = db
        self._cache: Optional[FundSnapshot] = None
        self._load()

    def _load(self) -> None:
        row = self._db.query_one("SELECT payload_json FROM fund_snapshots WHERE is_current=1 "
                                 "ORDER BY id DESC LIMIT 1")
        self._cache = FundSnapshot.from_payload(json.loads(row["payload_json"])) if row else None

    def current(self) -> Optional[FundSnapshot]:
        return self._cache

    def save(self, snapshot: FundSnapshot, uploaded_by: str) -> None:
        with self._db.transaction():
            self._db.execute("UPDATE fund_snapshots SET is_current=0")
            self._db.insert("INSERT INTO fund_snapshots(as_of, uploaded_by, uploaded_at, payload_json, is_current) "
                            "VALUES (?,?,?,?,1)",
                            (snapshot.as_of, uploaded_by, self._db.clock(), json.dumps(snapshot.to_payload())))
            self._db.execute("DELETE FROM fund_snapshots WHERE id NOT IN "
                             "(SELECT id FROM fund_snapshots ORDER BY id DESC LIMIT 2)")
        self._cache = FundSnapshot.from_payload(snapshot.to_payload())

    def has_previous(self) -> bool:
        return self._db.query_one("SELECT 1 FROM fund_snapshots WHERE is_current=0") is not None

    def rollback(self) -> bool:
        prev = self._db.query_one("SELECT id FROM fund_snapshots WHERE is_current=0 ORDER BY id DESC LIMIT 1")
        if prev is None:
            return False
        with self._db.transaction():
            self._db.execute("DELETE FROM fund_snapshots WHERE is_current=1")
            self._db.execute("UPDATE fund_snapshots SET is_current=1 WHERE id=?", (prev["id"],))
        self._load()
        return True

    def seed_if_empty(self, path: Path, universe) -> bool:
        if self._cache is not None or not Path(path).exists():
            return False
        self.save(parse_sheet(Path(path).read_bytes(), universe), "seed")
        return True
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/web/test_funds.py -q`
Expected: `13 passed`.

- [ ] **Step 5: Commit**

```bash
git add web/funds.py tests/web/test_funds.py
git commit -m "feat(web): parse and store the AUM 'Index Returns' sheet

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Public rows and the WebSocket broadcaster

**Files:**
- Create: `web/rows.py`, `web/broadcaster.py`, `tests/web/test_broadcaster.py`

**Interfaces:**
- Consumes: `screener.core.service.ScreenerService.row(index_id, today) -> RowData`, `RowData.to_dict()`, `.universe`.
- Produces:
  - `web.rows.public_row(row: RowData) -> dict` (no `etfs`/`index_funds`; AMFI note = `"Tracking-fund NAV"` + `" · %d %b %Y"` if dated); `web.rows.make_row_builder(service, today=today_ist) -> Callable[[Optional[Iterable[str]]], list[dict]]` (None = all rows in universe order).
  - `web.broadcaster.CLOSE` sentinel; `Client` (attr `queue: asyncio.Queue`, `dropped: bool`); `Broadcaster(build_rows, *, interval=1.0, queue_size=8, now_str: Callable[[], str], clock=time.time)` with `start(loop) -> None`, `mark_changed(ids: Iterable[str])` (thread-safe), `mark_all()` (thread-safe), `publish_status(state: str, message: str)` (thread-safe), property `status -> dict` (`{"type":"status","state","message","updated_at"}`), `snapshot() -> list[dict]`, `register() -> Client`, `unregister(client)`, property `client_count -> int`, `flush() -> bool`, `async run()`.
  - Quotes message: `{"type": "quotes", "rows": [...], "updated_at": "HH:MM:SS", "ts": <epoch float>}`.

- [ ] **Step 1: Write the failing tests**

`tests/web/test_broadcaster.py`:
```python
import asyncio

from screener.core.db import BarStore
from screener.core.service import ScreenerService
from web.broadcaster import CLOSE, Broadcaster
from web.rows import make_row_builder


class Rows:
    """Fake row builder: each build bumps a version so we can see rebuilt rows."""

    def __init__(self, ids):
        self.ids, self.version, self.calls = list(ids), 0, []

    def __call__(self, ids=None):
        self.version += 1
        self.calls.append(None if ids is None else sorted(ids))
        return [{"id": i, "v": self.version} for i in (self.ids if ids is None else sorted(ids))]


def make(ids=("A", "B", "C"), queue_size=8):
    rows = Rows(ids)
    b = Broadcaster(rows, queue_size=queue_size, now_str=lambda: "10:00:00", clock=lambda: 123.0)
    b.start(None)
    return b, rows


def drain(client):
    out = []
    while not client.queue.empty():
        out.append(client.queue.get_nowait())
    return out


def test_start_builds_snapshot():
    b, rows = make()
    assert [r["id"] for r in b.snapshot()] == ["A", "B", "C"]
    assert rows.calls == [None]


def test_flush_nothing_pending():
    b, _ = make()
    c = b.register()
    assert b.flush() is False
    assert drain(c) == []


def test_coalesces_changes_into_one_message():
    b, rows = make()
    c1, c2 = b.register(), b.register()
    b.mark_changed(["A"])
    b.mark_changed(["B", "A"])
    assert b.flush() is True
    for c in (c1, c2):
        (msg,) = drain(c)
        assert msg["type"] == "quotes" and msg["updated_at"] == "10:00:00" and msg["ts"] == 123.0
        assert [r["id"] for r in msg["rows"]] == ["A", "B"]
    assert rows.calls[-1] == ["A", "B"]
    snap = {r["id"]: r["v"] for r in b.snapshot()}
    assert snap["A"] == snap["B"] == 2 and snap["C"] == 1


def test_mark_all_rebuilds_everything():
    b, rows = make()
    c = b.register()
    b.mark_changed(["A"])
    b.mark_all()
    b.flush()
    (msg,) = drain(c)
    assert len(msg["rows"]) == 3 and rows.calls[-1] is None


def test_slow_client_dropped():
    b, _ = make(queue_size=2)
    slow, fast = b.register(), b.register()
    for _ in range(3):
        b.mark_changed(["A"])
        b.flush()
        drain(fast)
    assert slow.dropped and b.client_count == 1
    assert drain(slow) == [CLOSE]


def test_status_without_loop_and_with_loop():
    b, _ = make()
    assert b.status["state"] == "offline"
    b.publish_status("live", "Live")
    assert b.status == {"type": "status", "state": "live", "message": "Live", "updated_at": "—"}

    async def scenario():
        b2 = Broadcaster(Rows(["A"]), now_str=lambda: "x")
        b2.start(asyncio.get_running_loop())
        c = b2.register()
        b2.publish_status("busy", "Connecting")
        await asyncio.sleep(0)
        return drain(c)
    msgs = asyncio.run(scenario())
    assert msgs[0]["type"] == "status" and msgs[0]["state"] == "busy"


def test_unregister():
    b, _ = make()
    c = b.register()
    b.unregister(c)
    b.unregister(c)  # idempotent
    assert b.client_count == 0


def test_public_rows_hide_funds(universe, tmp_path):
    service = ScreenerService(universe, BarStore(tmp_path / "bars.db"))
    rows = make_row_builder(service)(None)
    assert len(rows) == 130
    assert all("etfs" not in r and "index_funds" not in r for r in rows)
    amfi = [i for i in universe if i.source == "amfi"]
    by_id = {r["id"]: r for r in rows}
    for info in amfi:
        assert by_id[info.id]["note"].startswith("Tracking-fund NAV")
        assert info.nav_fund_name not in by_id[info.id]["note"]
    one = make_row_builder(service)(["NIFTY 50"])
    assert [r["id"] for r in one] == ["NIFTY 50"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_broadcaster.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.broadcaster'`.

- [ ] **Step 3: Implement `web/rows.py`**

```python
"""Row dictionaries sent to the public page: returns only, no fund data."""
from typing import Callable, Iterable, Optional

from screener.core.config import today_ist
from screener.core.service import RowData

_FUND_KEYS = ("etfs", "index_funds")


def public_row(row: RowData) -> dict:
    d = row.to_dict()
    for key in _FUND_KEYS:
        d.pop(key, None)
    if d.get("source") == "amfi":
        when = row.result.as_of.strftime(" · %d %b %Y") if row.result.as_of else ""
        d["note"] = f"Tracking-fund NAV{when}"
    return d


def make_row_builder(service, today: Callable = today_ist) -> Callable[[Optional[Iterable[str]]], list[dict]]:
    def build(ids: Optional[Iterable[str]] = None) -> list[dict]:
        day = today()
        targets = [i.id for i in service.universe] if ids is None else list(ids)
        return [public_row(service.row(ix, day)) for ix in targets]
    return build
```

- [ ] **Step 4: Implement `web/broadcaster.py`**

```python
"""Fan-out of live rows to every viewer WebSocket.

Ticks only mark rows as changed; once per `interval` the changed rows are built once and one
message is queued per client. Each client has a small bounded queue; a client that falls behind
is dropped (its sender closes the socket with 1013) so it can never slow anyone else down."""
import asyncio
import logging
import threading
import time
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

CLOSE = object()  # sentinel: tells a client's sender task to close the socket


class Client:
    def __init__(self, queue_size: int):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
        self.dropped = False


class Broadcaster:
    def __init__(self, build_rows: Callable[[Optional[Iterable[str]]], list[dict]], *,
                 interval: float = 1.0, queue_size: int = 8, now_str: Callable[[], str],
                 clock: Callable[[], float] = time.time):
        self._build_rows = build_rows
        self.interval, self._queue_size = interval, queue_size
        self._now_str, self._clock = now_str, clock
        self._clients: set[Client] = set()
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._full = False
        self._snapshot: list[dict] = []
        self._pos: dict[str, int] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.updated_at = "—"
        self._state, self._message = "offline", "Not connected"

    def start(self, loop: Optional[asyncio.AbstractEventLoop]) -> None:
        self._loop = loop
        self._set_snapshot(self._build_rows(None))

    def _set_snapshot(self, rows: list[dict]) -> None:
        self._snapshot = rows
        self._pos = {r["id"]: i for i, r in enumerate(rows)}

    # ---------- producers (any thread) ----------
    def mark_changed(self, ids: Iterable[str]) -> None:
        with self._lock:
            self._pending.update(ids)

    def mark_all(self) -> None:
        with self._lock:
            self._full = True

    def publish_status(self, state: str, message: str) -> None:
        self._state, self._message = state, message
        msg = self.status
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._enqueue_all, msg)

    # ---------- readers ----------
    @property
    def status(self) -> dict:
        return {"type": "status", "state": self._state, "message": self._message, "updated_at": self.updated_at}

    def snapshot(self) -> list[dict]:
        return self._snapshot

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def register(self) -> Client:
        c = Client(self._queue_size)
        self._clients.add(c)
        return c

    def unregister(self, client: Client) -> None:
        self._clients.discard(client)

    # ---------- flushing (event loop) ----------
    def flush(self) -> bool:
        with self._lock:
            ids, full = self._pending, self._full
            self._pending, self._full = set(), False
        if full:
            changed = self._build_rows(None)
            self._set_snapshot(changed)
        elif ids:
            changed = self._build_rows(sorted(ids))
            snap = list(self._snapshot)
            for r in changed:
                i = self._pos.get(r["id"])
                if i is not None:
                    snap[i] = r
            self._snapshot = snap
        else:
            return False
        self.updated_at = self._now_str()
        self._enqueue_all({"type": "quotes", "rows": changed, "updated_at": self.updated_at,
                           "ts": self._clock()})
        return True

    def _enqueue_all(self, msg: dict) -> None:
        for c in list(self._clients):
            try:
                c.queue.put_nowait(msg)
            except asyncio.QueueFull:
                self._drop(c)

    def _drop(self, c: Client) -> None:
        self._clients.discard(c)
        c.dropped = True
        while not c.queue.empty():
            c.queue.get_nowait()
        c.queue.put_nowait(CLOSE)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - never let the broadcast loop die
                log.exception("broadcast flush failed")
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 -m pytest tests/web/test_broadcaster.py -q`
Expected: `9 passed`.

- [ ] **Step 6: Commit**

```bash
git add web/rows.py web/broadcaster.py tests/web/test_broadcaster.py
git commit -m "feat(web): coalescing WebSocket broadcaster and fund-free public rows

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Zerodha session manager and fake feed

**Files:**
- Create: `web/kite_session.py`, `web/fake_feed.py`, `tests/web/fakes.py`, `tests/web/test_kite_session.py`

**Interfaces:**
- Consumes: `Settings` (`kite_api_key`, `kite_api_secret`, `user_allowed`), `Database` (`insert/execute/query_one/clock/audit`), `ScreenerService` (`kite_tokens()`, `apply_quotes(quotes) -> set[str]`, `backfill_kite(client, today)`), `Broadcaster` (`mark_changed`, `mark_all`, `publish_status`), `screener.core.kite_client` (`KiteClient`, `LiveFeed`, `TokenError`, `extract_request_token`, `Quote`).
- Produces:
  - `web.kite_session`: `OFFLINE_MESSAGE: str`, `STATE_TTL_S = 600`, `trading_day(now: datetime) -> date`, `valid_until(day: date) -> datetime`, `KiteLoginError(code: str, message: str)` (attr `.code`), `KiteSessionManager(settings, db, service, broadcaster, fernet, *, kite_factory=KiteConnect, client_factory=KiteClient, feed_factory=LiveFeed, clock=now_ist, run_in_thread=<daemon thread starter>)` with `attach_loop(loop)`, `start_login(admin_id: int) -> str`, `complete_login(admin_id: int, request_token: str, state: str) -> str` (returns Kite user id), `connect_pasted(text: str) -> str`, `restore() -> bool`, `start_fake(feed_factory) -> None`, `expire_if_needed() -> None`, `has_stored_token() -> bool`, `cleanup_states() -> int`, `clear(reason: str = "cleared") -> None`, `stop() -> None`, property `connected -> bool`, attrs `kite_user_id`, `feed_state`, `feed_message`, `last_tick`, `status() -> dict` (`connected, kite_user_id, valid_until, feed_state, feed_message, last_tick`).
  - Error codes: `bad_state`, `bad_token`, `exchange_failed`, `user_not_allowed`, `invalid_token`, `not_configured`.
  - `web.fake_feed.FakeFeed(api_key, access_token, tokens, on_quotes, on_status, interval=0.25)` — same constructor keywords as `LiveFeed`.
  - `tests.web.fakes.FakeKite` with `.sessions: dict[request_token, (access_token, user_id)]`, `.valid: dict[access_token, user_id]`, `.feeds: list`, and `kite_factory(api_key)`, `client_factory(api_key, access_token)`, `feed_factory(api_key, access_token, tokens, on_quotes, on_status)`.

- [ ] **Step 1: Write the test fakes**

`tests/web/fakes.py`:
```python
"""In-memory stand-ins for kiteconnect / KiteClient / LiveFeed."""
from kiteconnect import exceptions as kex

from screener.core.kite_client import TokenError


class _FakeKiteConnect:
    def __init__(self, owner, api_key):
        self.owner, self.api_key = owner, api_key

    def login_url(self):
        return f"https://kite.zerodha.com/connect/login?api_key={self.api_key}&v=3"

    def generate_session(self, request_token, api_secret):
        if request_token not in self.owner.sessions:
            raise kex.TokenException("Token is invalid or has expired.")
        access, user = self.owner.sessions[request_token]
        return {"access_token": access, "user_id": user}


class _FakeClient:
    def __init__(self, owner, access_token):
        self.owner, self.token = owner, access_token
        self.kite = self

    def validate(self):
        if self.token not in self.owner.valid:
            raise TokenError("Token invalid or expired")
        return "Test User"

    def profile(self):
        if self.token not in self.owner.valid:
            raise kex.TokenException("bad token")
        return {"user_id": self.owner.valid[self.token]}

    def daily_bars(self, instrument_token, start, end):
        return []


class _FakeFeed:
    def __init__(self, access_token, tokens, on_quotes, on_status):
        self.access_token, self.tokens = access_token, tokens
        self.on_quotes, self.on_status = on_quotes, on_status
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeKite:
    def __init__(self):
        self.sessions = {}
        self.valid = {}
        self.feeds = []

    def kite_factory(self, api_key):
        return _FakeKiteConnect(self, api_key)

    def client_factory(self, api_key, access_token):
        return _FakeClient(self, access_token)

    def feed_factory(self, api_key, access_token, tokens, on_quotes, on_status):
        f = _FakeFeed(access_token, list(tokens), on_quotes, on_status)
        self.feeds.append(f)
        return f
```

- [ ] **Step 2: Write the failing tests**

`tests/web/test_kite_session.py`:
```python
from datetime import date, datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from screener.core.config import IST
from screener.core.db import BarStore
from screener.core.kite_client import Quote
from screener.core.service import ScreenerService
from tests.web.fakes import FakeKite
from web.broadcaster import Broadcaster
from web.kite_session import (OFFLINE_MESSAGE, KiteLoginError, KiteSessionManager, trading_day,
                              valid_until)
from web.rows import make_row_builder
from web.settings import Settings


class IstClock:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


def state_of(url: str) -> str:
    return parse_qs(urlparse(url).query)["redirect_params"][0].split("=", 1)[1]


@pytest.fixture
def env(tmp_path, db, universe):
    settings = Settings.from_env({"KITE_API_KEY": "key", "KITE_API_SECRET": "secret",
                                  "KITE_ALLOWED_USER_IDS": "AB1234", "DATA_DIR": str(tmp_path)})
    service = ScreenerService(universe, BarStore(tmp_path / "bars.db"))
    bc = Broadcaster(make_row_builder(service), now_str=lambda: "10:00:00")
    bc.start(None)
    fk = FakeKite()
    fk.sessions["rt1"] = ("acc1", "AB1234")
    fk.valid["acc1"] = "AB1234"
    ist = IstClock(datetime(2026, 11, 30, 10, 0, tzinfo=IST))
    fernet = Fernet(Fernet.generate_key())

    def manager():
        return KiteSessionManager(settings, db, service, bc, fernet, kite_factory=fk.kite_factory,
                                  client_factory=fk.client_factory, feed_factory=fk.feed_factory,
                                  clock=ist, run_in_thread=lambda fn: fn())
    return SimpleNamespace(mgr=manager(), manager=manager, fk=fk, ist=ist, db=db, fernet=fernet, bc=bc,
                           service=service)


def test_trading_day_boundary():
    assert trading_day(datetime(2026, 11, 30, 5, 59, tzinfo=IST)) == date(2026, 11, 29)
    assert trading_day(datetime(2026, 11, 30, 6, 0, tzinfo=IST)) == date(2026, 11, 30)
    assert valid_until(date(2026, 11, 30)) == datetime(2026, 12, 1, 6, 0, tzinfo=IST)


def test_login_url_carries_state(env):
    url = env.mgr.start_login(1)
    assert url.startswith("https://kite.zerodha.com/connect/login?api_key=key&v=3&redirect_params=state%3D")
    assert env.db.query_one("SELECT admin_id FROM kite_state WHERE state=?", (state_of(url),))["admin_id"] == 1


def test_complete_login_happy_path(env):
    assert env.bc.status["message"] == "Not connected"
    url = env.mgr.start_login(1)
    assert env.mgr.complete_login(1, "rt1", state_of(url)) == "AB1234"
    assert env.mgr.connected and env.fk.feeds[-1].started
    row = env.db.query_one("SELECT * FROM kite_token WHERE id=1")
    assert env.fernet.decrypt(row["enc_token"]) == b"acc1"
    assert row["kite_user_id"] == "AB1234" and row["trading_day"] == "2026-11-30"
    st = env.mgr.status()
    assert st["kite_user_id"] == "AB1234" and st["valid_until"].startswith("2026-12-01T06:00")


def test_state_is_single_use(env):
    url = env.mgr.start_login(1)
    env.mgr.complete_login(1, "rt1", state_of(url))
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(1, "rt1", state_of(url))
    assert e.value.code == "bad_state"


def test_state_bound_to_admin(env):
    url = env.mgr.start_login(1)
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(2, "rt1", state_of(url))
    assert e.value.code == "bad_state" and not env.mgr.connected


def test_state_expires(env):
    url = env.mgr.start_login(1)
    env.db.clock.advance(601)
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(1, "rt1", state_of(url))
    assert e.value.code == "bad_state"


def test_bad_request_token(env):
    url = env.mgr.start_login(1)
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(1, "unknown", state_of(url))
    assert e.value.code == "exchange_failed"
    url = env.mgr.start_login(1)
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(1, "bad token!", state_of(url))
    assert e.value.code == "bad_token"


def test_disallowed_user_is_rejected(env):
    env.fk.sessions["rt2"] = ("acc2", "ZZ9999")
    env.fk.valid["acc2"] = "ZZ9999"
    url = env.mgr.start_login(1)
    with pytest.raises(KiteLoginError) as e:
        env.mgr.complete_login(1, "rt2", state_of(url))
    assert e.value.code == "user_not_allowed"
    assert not env.mgr.connected and env.db.query_one("SELECT 1 FROM kite_token") is None


def test_connect_pasted_access_token_and_url(env):
    assert env.mgr.connect_pasted("  acc1 ") == "AB1234"
    env.fk.sessions["rt9"] = ("acc1", "AB1234")
    assert env.mgr.connect_pasted("https://x/admin/kite/callback?request_token=rt9&status=success") == "AB1234"
    with pytest.raises(KiteLoginError) as e:
        env.mgr.connect_pasted("nonsense")
    assert e.value.code == "invalid_token"


def test_restore_same_day(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    fresh = env.manager()
    assert fresh.restore() is True and fresh.connected and fresh.kite_user_id == "AB1234"


def test_restore_next_trading_day_discards(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    env.ist.dt = datetime(2026, 12, 1, 7, 0, tzinfo=IST)
    fresh = env.manager()
    assert fresh.restore() is False and not fresh.connected
    assert env.db.query_one("SELECT 1 FROM kite_token") is None


def test_restore_with_rejected_token_discards(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    del env.fk.valid["acc1"]
    fresh = env.manager()
    assert fresh.restore() is False and env.db.query_one("SELECT 1 FROM kite_token") is None


def test_expire_at_six_am(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    feed = env.fk.feeds[-1]
    env.ist.dt = datetime(2026, 12, 1, 6, 1, tzinfo=IST)
    assert not env.mgr.connected
    env.mgr.expire_if_needed()
    assert feed.stopped and env.db.query_one("SELECT 1 FROM kite_token") is None
    assert env.bc.status["message"] == OFFLINE_MESSAGE


def test_feed_403_clears_token(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    env.fk.feeds[-1].on_status("error", "403 Forbidden")
    assert not env.mgr.connected and env.db.query_one("SELECT 1 FROM kite_token") is None
    assert env.db.recent_audit(1)[0]["event"] == "kite_token_expired"


def test_stale_feed_callbacks_ignored(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    old = env.fk.feeds[-1]
    env.mgr.connect_pasted("acc1")
    assert old.stopped
    old.on_status("error", "403 Forbidden")
    assert env.mgr.connected


def test_quotes_and_status_flow(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    feed = env.fk.feeds[-1]
    feed.on_status("live", "")
    assert env.bc.status["state"] == "live" and env.bc.status["message"] == "Live"
    token = env.service.kite_tokens()[0]
    feed.on_quotes([Quote(token, 101.0, 100.0, 100.0, datetime(2026, 11, 30, 10, 0))])
    assert env.mgr.last_tick is not None
    assert env.bc.flush() is True


def test_cleanup_states(env):
    env.mgr.start_login(1)
    env.db.clock.advance(601)
    assert env.mgr.cleanup_states() == 1


def test_not_configured(env, tmp_path, db):
    s = Settings.from_env({"DATA_DIR": str(tmp_path)})
    m = KiteSessionManager(s, db, env.service, env.bc, env.fernet, kite_factory=env.fk.kite_factory)
    with pytest.raises(KiteLoginError) as e:
        m.start_login(1)
    assert e.value.code == "not_configured"
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_kite_session.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.kite_session'`.

- [ ] **Step 4: Implement `web/kite_session.py`**

```python
"""The one Zerodha session for the whole app.

Login: the admin's browser goes to Kite with a single-use `state`; Kite redirects back with
`request_token` + `state`; we check the state, exchange the token, check the Zerodha user id,
store the access token encrypted and start the single LiveFeed. Tokens die at 06:00 IST."""
import logging
import secrets
import threading
from datetime import date, datetime, time as dtime, timedelta
from typing import Callable, Optional
from urllib.parse import quote

from cryptography.fernet import InvalidToken
from kiteconnect import KiteConnect
from kiteconnect import exceptions as kex

from screener.core.config import IST, now_ist
from screener.core.kite_client import KiteClient, LiveFeed, TokenError, extract_request_token

log = logging.getLogger(__name__)

STATE_TTL_S = 600
RESET_TIME = dtime(6, 0)
OFFLINE_MESSAGE = "Live prices resume after the daily login - showing last closing values"
_PUBLIC_MESSAGES = {"live": "Live", "busy": "Connecting to live feed…",
                    "reconnecting": "Reconnecting to live feed…"}


def trading_day(now: datetime) -> date:
    """Kite tokens are valid until 06:00 IST the next morning."""
    return (now.astimezone(IST) - timedelta(hours=6)).date()


def valid_until(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), RESET_TIME, tzinfo=IST)


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True).start()


class KiteLoginError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class KiteSessionManager:
    def __init__(self, settings, db, service, broadcaster, fernet, *, kite_factory=KiteConnect,
                 client_factory=KiteClient, feed_factory=LiveFeed, clock: Callable[[], datetime] = now_ist,
                 run_in_thread: Callable[[Callable[[], None]], None] = _thread):
        self._s, self._db, self._service, self._bc, self._fernet = settings, db, service, broadcaster, fernet
        self._kite_factory, self._client_factory, self._feed_factory = kite_factory, client_factory, feed_factory
        self._clock, self._run_in_thread = clock, run_in_thread
        self._lock = threading.Lock()
        self._loop = None
        self._gen = 0
        self._feed = None
        self.kite_user_id: Optional[str] = None
        self.day: Optional[date] = None
        self.feed_state, self.feed_message = "offline", "Not connected"
        self.last_tick: Optional[datetime] = None

    def attach_loop(self, loop) -> None:
        self._loop = loop

    # ---------- state ----------
    @property
    def connected(self) -> bool:
        return self._feed is not None and self.day == trading_day(self._clock())

    def status(self) -> dict:
        return {"connected": self.connected, "kite_user_id": self.kite_user_id,
                "valid_until": valid_until(self.day).isoformat() if self.day else None,
                "feed_state": self.feed_state, "feed_message": self.feed_message,
                "last_tick": self.last_tick.isoformat() if self.last_tick else None}

    def has_stored_token(self) -> bool:
        return self._db.query_one("SELECT 1 FROM kite_token WHERE id=1") is not None

    # ---------- login ----------
    def _require_config(self) -> None:
        if not (self._s.kite_api_key and self._s.kite_api_secret):
            raise KiteLoginError("not_configured", "Kite API key/secret are not configured on the server.")

    def start_login(self, admin_id: int) -> str:
        self._require_config()
        state = secrets.token_urlsafe(24)
        self._db.insert("INSERT INTO kite_state(state, admin_id, created_at) VALUES (?,?,?)",
                        (state, admin_id, self._db.clock()))
        base = self._kite_factory(api_key=self._s.kite_api_key).login_url()
        return f"{base}&redirect_params={quote('state=' + state, safe='')}"

    def _consume_state(self, admin_id: int, state: str) -> None:
        row = self._db.query_one("SELECT admin_id, created_at FROM kite_state WHERE state=?", (state or "",))
        if row is not None:
            self._db.execute("DELETE FROM kite_state WHERE state=?", (state,))
        if (row is None or row["admin_id"] != admin_id
                or self._db.clock() - row["created_at"] > STATE_TTL_S):
            raise KiteLoginError("bad_state", "This login link has expired. Click Connect Zerodha again.")

    def _exchange(self, request_token: str) -> tuple[str, str]:
        if not request_token or not request_token.isalnum():
            raise KiteLoginError("bad_token", "Zerodha did not send a valid login token. Please try again.")
        kite = self._kite_factory(api_key=self._s.kite_api_key)
        try:
            sess = kite.generate_session(request_token, api_secret=self._s.kite_api_secret)
        except kex.TokenException as e:
            raise KiteLoginError("exchange_failed", "Zerodha rejected the login (it expired or was already "
                                                    "used). Click Connect Zerodha again.") from e
        except Exception as e:  # noqa: BLE001 - network / Kite outage
            log.exception("Kite generate_session failed")
            raise KiteLoginError("exchange_failed", "Could not reach Zerodha. Please try again.") from e
        return sess["access_token"], str(sess.get("user_id", "")).upper()

    def complete_login(self, admin_id: int, request_token: str, state: str) -> str:
        self._require_config()
        self._consume_state(admin_id, state)
        access, user_id = self._exchange(request_token)
        return self._activate(access, user_id)

    def connect_pasted(self, text: str) -> str:
        """Fallback: the admin pastes the redirected address or a raw access token."""
        self._require_config()
        text = (text or "").strip()
        rt = extract_request_token(text)
        if rt:
            access, user_id = self._exchange(rt)
            return self._activate(access, user_id)
        try:
            user_id = str(self._client_factory(self._s.kite_api_key, text).kite.profile()["user_id"]).upper()
        except Exception as e:  # noqa: BLE001
            raise KiteLoginError("invalid_token", "That token was not accepted by Zerodha.") from e
        return self._activate(text, user_id)

    def _activate(self, access_token: str, user_id: str) -> str:
        if not self._s.user_allowed(user_id):
            raise KiteLoginError("user_not_allowed", f"Zerodha account {user_id or '?'} is not allowed for this app.")
        client = self._client_factory(self._s.kite_api_key, access_token)
        try:
            client.validate()
        except TokenError as e:
            raise KiteLoginError("invalid_token", "Zerodha did not accept the session. Please try again.") from e
        day = trading_day(self._clock())
        self._db.execute(
            "INSERT INTO kite_token(id, enc_token, kite_user_id, trading_day, created_at) VALUES (1,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET enc_token=excluded.enc_token, kite_user_id=excluded.kite_user_id, "
            "trading_day=excluded.trading_day, created_at=excluded.created_at",
            (self._fernet.encrypt(access_token.encode()), user_id, day.isoformat(), self._db.clock()))
        self._launch(self._feed_factory, access_token, user_id, day)
        self._run_in_thread(lambda: self._backfill(client))
        return user_id

    # ---------- restore / expiry ----------
    def restore(self) -> bool:
        row = self._db.query_one("SELECT enc_token, kite_user_id, trading_day FROM kite_token WHERE id=1")
        if row is None:
            return False
        day = trading_day(self._clock())
        if row["trading_day"] != day.isoformat():
            self.clear("expired")
            return False
        try:
            token = self._fernet.decrypt(row["enc_token"]).decode()
        except InvalidToken:
            log.warning("Stored Kite token could not be decrypted (TOKEN_ENC_KEY changed?)")
            self.clear("undecryptable")
            return False
        client = self._client_factory(self._s.kite_api_key, token)
        try:
            client.validate()
        except TokenError:
            self.clear("token_rejected")
            return False
        except Exception:  # noqa: BLE001 - Kite unreachable: keep the token, jobs retry later
            log.warning("Could not validate stored Kite token; will retry", exc_info=True)
            return False
        self._launch(self._feed_factory, token, row["kite_user_id"], day)
        self._run_in_thread(lambda: self._backfill(client))
        log.info("Restored Kite session for %s", row["kite_user_id"])
        return True

    def expire_if_needed(self) -> None:
        if self._feed is not None and self.day != trading_day(self._clock()):
            self.clear("expired")

    def cleanup_states(self) -> int:
        return self._db.execute("DELETE FROM kite_state WHERE created_at < ?", (self._db.clock() - STATE_TTL_S,))

    def start_fake(self, feed_factory) -> None:
        """Dev / load test only: synthetic ticks without Zerodha."""
        self._launch(feed_factory, "fake", "FAKE", trading_day(self._clock()))

    # ---------- feed ----------
    def _launch(self, factory, token: str, user_id: str, day: date) -> None:
        with self._lock:
            old = self._feed
            self._gen += 1
            gen = self._gen
            self._feed = None
            self.kite_user_id, self.day = user_id, day
        if old is not None:
            self._safe_stop(old)
        feed = factory(self._s.kite_api_key or "fake", token, self._service.kite_tokens(),
                       on_quotes=self._quotes_cb(gen), on_status=self._status_cb(gen))
        with self._lock:
            self._feed = feed
        self.feed_state, self.feed_message = "busy", "Connecting"
        self._bc.publish_status("busy", _PUBLIC_MESSAGES["busy"])
        feed.start()

    def _quotes_cb(self, gen: int):
        def on_quotes(quotes) -> None:
            if gen == self._gen:
                self._call_on_loop(self._apply_quotes, gen, quotes)
        return on_quotes

    def _apply_quotes(self, gen: int, quotes) -> None:
        if gen != self._gen:
            return
        changed = self._service.apply_quotes(quotes)
        self.last_tick = self._clock()
        if changed:
            self._bc.mark_changed(changed)

    def _status_cb(self, gen: int):
        def on_status(state: str, message: str) -> None:
            if gen != self._gen:
                return
            self.feed_state, self.feed_message = state, message or state
            if state == "error" and "403" in (message or ""):
                self._call_on_loop(self._clear_if_current, gen)
                return
            public = _PUBLIC_MESSAGES.get(state, "Live feed interrupted - showing last prices")
            self._bc.publish_status(state, public if self.connected else OFFLINE_MESSAGE)
        return on_status

    def _clear_if_current(self, gen: int) -> None:
        if gen == self._gen:
            self.clear("token_rejected")

    def _call_on_loop(self, fn, *args) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(fn, *args)
        else:
            fn(*args)

    def _backfill(self, client) -> None:
        try:
            self._service.backfill_kite(client, self._clock().date())
            self._bc.mark_all()
        except TokenError:
            log.warning("Kite rejected the token during history backfill")
        except Exception:  # noqa: BLE001
            log.exception("History backfill failed")

    @staticmethod
    def _safe_stop(feed) -> None:
        try:
            feed.stop()
        except Exception:  # noqa: BLE001
            log.warning("Stopping the live feed failed", exc_info=True)

    def clear(self, reason: str = "cleared") -> None:
        with self._lock:
            feed, self._feed = self._feed, None
            self._gen += 1
            had_session = self.kite_user_id is not None
            self.kite_user_id, self.day = None, None
        if feed is not None:
            self._safe_stop(feed)
        self._db.execute("DELETE FROM kite_token WHERE id=1")
        if had_session:
            self._db.audit("kite_token_expired", detail=reason)
        self.feed_state, self.feed_message = "offline", "Not connected"
        self._bc.publish_status("offline", OFFLINE_MESSAGE)

    def stop(self) -> None:
        with self._lock:
            feed, self._feed = self._feed, None
            self._gen += 1
        if feed is not None:
            self._safe_stop(feed)
```

- [ ] **Step 5: Implement `web/fake_feed.py`**

```python
"""Synthetic tick stream with LiveFeed's interface, for local development and load tests.
Enabled only with FAKE_FEED=1 (refused in prod by Settings)."""
import random
import threading

from screener.core.config import now_ist
from screener.core.kite_client import Quote


class FakeFeed:
    def __init__(self, api_key, access_token, tokens, on_quotes, on_status, interval: float = 0.25):
        self._tokens = list(tokens)
        self._on_quotes, self._on_status = on_quotes, on_status
        self._interval = interval
        self._stop = threading.Event()
        self._prices = {t: 1000.0 for t in self._tokens}

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        self._on_status("live", "")
        rng = random.Random()
        while not self._stop.wait(self._interval):
            ts = now_ist().replace(tzinfo=None)
            quotes = []
            for t in self._tokens:
                self._prices[t] *= 1 + rng.uniform(-0.0005, 0.0005)
                quotes.append(Quote(t, round(self._prices[t], 2), 1000.0, 1000.0, ts))
            self._on_quotes(quotes)

    def stop(self) -> None:
        self._stop.set()
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `python3 -m pytest tests/web/test_kite_session.py -q`
Expected: `19 passed`.

- [ ] **Step 7: Commit**

```bash
git add web/kite_session.py web/fake_feed.py tests/web/fakes.py tests/web/test_kite_session.py
git commit -m "feat(web): Zerodha session manager with state check, encrypted token and restore

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Alerts and background jobs

**Files:**
- Create: `web/alerts.py`, `web/jobs.py`, `tests/web/test_jobs.py`

**Interfaces:**
- Consumes: kite manager attrs/methods `connected`, `feed_state`, `feed_message`, `has_stored_token()`, `restore()`, `expire_if_needed()`, `cleanup_states()` (Task 5); service `refresh_amfi(fetch)`, `capture_closes(now) -> int`; auth `cleanup()` (Task 2).
- Produces:
  - `web.alerts.Alerts(topic_arn: str, region: str, *, publisher=None, clock=now_ist)` with `notify(key: str, subject: str, body: str) -> bool` (False if already sent today for that key).
  - `web.jobs.Jobs(service, kite, auth, alerts, amfi_fetch, *, on_data_changed: Callable[[], None], clock=now_ist, to_thread=asyncio.to_thread)` with `async tick() -> None`, `async run(interval: float = 30.0)`.

- [ ] **Step 1: Write the failing tests**

`tests/web/test_jobs.py`:
```python
import asyncio
from datetime import datetime

from screener.core.config import IST
from web.alerts import Alerts
from web.jobs import Jobs


def at(h, m, day=30):  # 30 Nov 2026 is a Monday; 5 Dec is a Saturday
    return datetime(2026, 11, day, h, m, tzinfo=IST) if day <= 30 else datetime(2026, 12, day - 30, h, m, tzinfo=IST)


class Now:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


class StubKite:
    def __init__(self):
        self.connected, self.feed_state, self.feed_message = False, "offline", ""
        self.stored, self.restores, self.expiries, self.cleanups = False, 0, 0, 0

    def has_stored_token(self):
        return self.stored

    def restore(self):
        self.restores += 1
        return False

    def expire_if_needed(self):
        self.expiries += 1

    def cleanup_states(self):
        self.cleanups += 1
        return 0


class StubService:
    def __init__(self, fail_amfi=False):
        self.amfi, self.closes, self.fail_amfi = 0, 0, fail_amfi

    def refresh_amfi(self, fetch):
        self.amfi += 1
        if self.fail_amfi:
            raise RuntimeError("AMFI down")
        return []

    def capture_closes(self, now):
        self.closes += 1
        return 3


class StubAuth:
    def __init__(self):
        self.cleanups = 0

    def cleanup(self):
        self.cleanups += 1
        return 0


class StubAlerts:
    def __init__(self):
        self.keys = []

    def notify(self, key, subject, body):
        if key in self.keys:
            return False
        self.keys.append(key)
        return True


async def inline(fn, *args):
    return fn(*args)


def make(now, service=None):
    kite, svc, auth, alerts, changed = StubKite(), service or StubService(), StubAuth(), StubAlerts(), []
    jobs = Jobs(svc, kite, auth, alerts, amfi_fetch=lambda code: [], on_data_changed=lambda: changed.append(1),
                clock=now, to_thread=inline)
    return jobs, kite, svc, auth, alerts, changed


def run(jobs):
    asyncio.run(jobs.tick())


def test_amfi_runs_at_boot_and_again_at_8():
    now = Now(at(7, 0))
    jobs, _, svc, _, _, changed = make(now)
    run(jobs)
    run(jobs)
    assert svc.amfi == 1 and changed == [1]
    now.dt = at(8, 1)
    run(jobs)
    assert svc.amfi == 2
    run(jobs)
    assert svc.amfi == 2


def test_failing_job_does_not_stop_others():
    jobs, kite, svc, auth, _, _ = make(Now(at(7, 0)), service=StubService(fail_amfi=True))
    run(jobs)
    assert svc.amfi == 1 and kite.expiries == 1 and auth.cleanups == 1


def test_restore_throttled_to_five_minutes():
    now = Now(at(9, 0))
    jobs, kite, *_ = make(now)
    kite.stored = True
    run(jobs)
    run(jobs)
    assert kite.restores == 1
    now.dt = at(9, 5)
    run(jobs)
    assert kite.restores == 2


def test_not_connected_alert_weekday_after_0920_once():
    now = Now(at(9, 10))
    jobs, _, _, _, alerts, _ = make(now)
    run(jobs)
    assert alerts.keys == []
    now.dt = at(9, 25)
    run(jobs)
    run(jobs)
    assert alerts.keys == ["not_connected"]


def test_no_alert_on_saturday():
    jobs, _, _, _, alerts, _ = make(Now(at(9, 30, day=35)))  # Sat 5 Dec 2026
    run(jobs)
    assert alerts.keys == []


def test_feed_down_alert_after_ten_minutes():
    now = Now(at(11, 0))
    jobs, kite, _, _, alerts, _ = make(now)
    kite.connected, kite.feed_state = True, "reconnecting"
    run(jobs)
    now.dt = at(11, 9)
    run(jobs)
    assert alerts.keys == []
    now.dt = at(11, 10)
    run(jobs)
    assert alerts.keys == ["feed_down_1100"]
    kite.feed_state = "live"
    run(jobs)
    kite.feed_state = "error"
    now.dt = at(11, 30)
    run(jobs)
    now.dt = at(11, 41)
    run(jobs)
    assert alerts.keys == ["feed_down_1100", "feed_down_1130"]


def test_closes_captured_after_market():
    now = Now(at(15, 20))
    jobs, kite, svc, _, _, changed = make(now)
    kite.connected = True
    run(jobs)
    assert svc.closes == 0
    now.dt = at(15, 35)
    run(jobs)
    assert svc.closes == 1 and len(changed) == 2  # AMFI at boot + closes


def test_alerts_dedupe_and_publish():
    sent = []

    class Pub:
        def publish(self, **kw):
            sent.append(kw)

    a = Alerts("arn:aws:sns:ap-south-1:1:t", "ap-south-1", publisher=Pub(), clock=lambda: at(9, 30))
    assert a.notify("k", "Subject", "Body") is True
    assert a.notify("k", "Subject", "Body") is False
    assert sent == [{"TopicArn": "arn:aws:sns:ap-south-1:1:t", "Subject": "Subject", "Message": "Body"}]
    assert Alerts("", "ap-south-1", clock=lambda: at(9, 30)).notify("k", "s", "b") is True  # log only
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_jobs.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.jobs'`.

- [ ] **Step 3: Implement `web/alerts.py`**

```python
"""Operator alerts: always logged; also emailed through SNS when ALERT_SNS_TOPIC_ARN is set.
Each key is sent at most once per IST day."""
import logging
from typing import Callable

from screener.core.config import now_ist

log = logging.getLogger(__name__)


class Alerts:
    def __init__(self, topic_arn: str, region: str, *, publisher=None, clock: Callable = now_ist):
        self._topic, self._region, self._publisher, self._clock = topic_arn, region, publisher, clock
        self._sent: set = set()

    def _client(self):
        if self._publisher is None:
            import boto3
            self._publisher = boto3.client("sns", region_name=self._region)
        return self._publisher

    def notify(self, key: str, subject: str, body: str) -> bool:
        k = (key, self._clock().date())
        if k in self._sent:
            return False
        self._sent.add(k)
        log.warning("ALERT %s: %s", subject, body)
        if self._topic:
            try:
                self._client().publish(TopicArn=self._topic, Subject=subject[:100], Message=body)
            except Exception:  # noqa: BLE001 - alerting must never crash the app
                log.exception("SNS publish failed")
        return True
```

- [ ] **Step 4: Implement `web/jobs.py`**

```python
"""Background schedule (IST), run every 30 s by one asyncio task. Each job catches its own errors."""
import asyncio
import logging
from datetime import datetime, time as dtime, timedelta
from typing import Callable, Optional

from screener.core.config import MARKET_CLOSE, MARKET_OPEN, now_ist

log = logging.getLogger(__name__)

AMFI_TIME = dtime(8, 0)
NOT_CONNECTED_ALERT_TIME = dtime(9, 20)
CLOSE_CAPTURE_END = dtime(16, 0)
FEED_DOWN_AFTER = timedelta(minutes=10)
RESTORE_EVERY = timedelta(minutes=5)
CLEANUP_EVERY = timedelta(hours=1)


class Jobs:
    def __init__(self, service, kite, auth, alerts, amfi_fetch, *, on_data_changed: Callable[[], None],
                 clock: Callable[[], datetime] = now_ist, to_thread=asyncio.to_thread):
        self._service, self._kite, self._auth, self._alerts = service, kite, auth, alerts
        self._amfi_fetch, self._on_data_changed = amfi_fetch, on_data_changed
        self._clock, self._to_thread = clock, to_thread
        self._amfi_last: Optional[datetime] = None
        self._restore_last: Optional[datetime] = None
        self._cleanup_last: Optional[datetime] = None
        self._not_live_since: Optional[datetime] = None

    async def tick(self) -> None:
        now = self._clock()
        for job in (self._amfi, self._expiry, self._restore, self._closes, self._alerts_job, self._cleanup):
            try:
                await job(now)
            except Exception:  # noqa: BLE001
                log.exception("background job %s failed", job.__name__)

    async def run(self, interval: float = 30.0) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(interval)

    async def _amfi(self, now: datetime) -> None:
        eight = now.replace(hour=AMFI_TIME.hour, minute=AMFI_TIME.minute, second=0, microsecond=0)
        if self._amfi_last is None or (now >= eight and self._amfi_last < eight):
            self._amfi_last = now
            await self._to_thread(self._service.refresh_amfi, self._amfi_fetch)
            self._on_data_changed()

    async def _expiry(self, now: datetime) -> None:
        self._kite.expire_if_needed()

    async def _restore(self, now: datetime) -> None:
        if self._kite.connected or not self._kite.has_stored_token():
            return
        if self._restore_last is None or now - self._restore_last >= RESTORE_EVERY:
            self._restore_last = now
            await self._to_thread(self._kite.restore)

    async def _closes(self, now: datetime) -> None:
        if self._kite.connected and now.weekday() < 5 and MARKET_CLOSE <= now.time() <= CLOSE_CAPTURE_END:
            if self._service.capture_closes(now):
                self._on_data_changed()

    async def _alerts_job(self, now: datetime) -> None:
        weekday = now.weekday() < 5
        if weekday and NOT_CONNECTED_ALERT_TIME <= now.time() < MARKET_CLOSE and not self._kite.connected:
            self._alerts.notify("not_connected", "Zerodha not connected",
                                "Nobody has connected Zerodha today, so viewers see last closing values. "
                                "Open /admin and click Connect Zerodha.")
        in_market = weekday and MARKET_OPEN <= now.time() <= MARKET_CLOSE
        if in_market and self._kite.connected and self._kite.feed_state != "live":
            if self._not_live_since is None:
                self._not_live_since = now
            if now - self._not_live_since >= FEED_DOWN_AFTER:
                since = self._not_live_since
                self._alerts.notify(f"feed_down_{since:%H%M}", "Live feed down",
                                    f"The Kite live feed has not been live since {since:%H:%M} IST "
                                    f"({self._kite.feed_message}).")
        else:
            self._not_live_since = None

    async def _cleanup(self, now: datetime) -> None:
        if self._cleanup_last is None or now - self._cleanup_last >= CLEANUP_EVERY:
            self._cleanup_last = now
            self._auth.cleanup()
            self._kite.cleanup_states()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 -m pytest tests/web/test_jobs.py -q`
Expected: `8 passed`.

- [ ] **Step 6: Commit**

```bash
git add web/alerts.py web/jobs.py tests/web/test_jobs.py
git commit -m "feat(web): background jobs (AMFI, expiry, restore, closes, alerts) and SNS alerts

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: App factory, routes and API tests

**Files:**
- Create: `web/logs.py`, `web/deps.py`, `web/routes_public.py`, `web/routes_admin.py`, `web/app.py`, `tests/web/test_api.py`, `tests/web/test_logs.py`, placeholder `web/static/admin.html` (replaced in Task 9)
- Rewrite: `web/server.py`
- Delete: `tests/test_web.py`

**Interfaces:**
- Consumes: everything from Tasks 1–6.
- Produces:
  - `web.logs.configure_logging(level=logging.INFO) -> None`, `web.logs.RedactTokens(logging.Filter)`.
  - `web.deps`: `SESSION_COOKIE = "__Host-sid"`, `AppState` dataclass (`settings, universe, service, db, auth, funds, broadcaster, kite, jobs, login_limiter, pending_uploads: dict`), `get_ctx(request) -> AppState`, `client_ip(request) -> str`, `require_admin(request) -> Session`, `require_csrf(request) -> Session`.
  - `web.app.create_app(settings: Settings, *, kite_kwargs: Optional[dict] = None, start_background: bool = True) -> FastAPI` (`app.state.ctx` is the `AppState`).
  - HTTP API (all JSON):
    - `GET /healthz` → `{"ok": true}`; `GET /api/rows` → list of public rows; `GET /api/status` → `{"type","state","message","updated_at"}`; `WS /ws`.
    - `GET /admin` (HTML, `X-Robots-Tag: noindex, nofollow`).
    - `POST /api/admin/login {username,password}` → `{"username","csrf"}` + cookie; 401 bad creds; 429 throttled.
    - `POST /api/admin/logout` (CSRF) → `{"ok": true}`.
    - `GET /api/admin/me` → `{"username","csrf"}`.
    - `GET /api/admin/status` → `{"kite": kite.status(), "viewers": int, "funds_as_of": str|null, "has_previous_funds": bool}`.
    - `POST /api/admin/kite/start` (CSRF) → `{"url"}`.
    - `GET /admin/kite/callback?request_token&state&status` → 303 to `/admin?kite=connected` or `/admin?kite=error&reason=<code>` (codes from Task 5 plus `signed_out`, `cancelled`).
    - `POST /api/admin/kite/token {token}` (CSRF) → `{"ok": true, "kite_user_id"}`; 400 `{"detail"}`.
    - `GET /api/admin/funds` → payload (Task 3 shape) or `{"as_of": null, "indices": {}}`.
    - `POST /api/admin/funds/preview` (CSRF, multipart `file`) → `{"ok": true, "upload_id","as_of","index_count","fund_count","warnings","changes"}` or 422 `{"ok": false, "errors": [...]}`.
    - `POST /api/admin/funds/commit {upload_id}` (CSRF) → `{"ok": true, "as_of"}`; 400 if unknown/expired.
    - `POST /api/admin/funds/rollback` (CSRF) → `{"ok": true, "as_of"}`; 400 if nothing to roll back.
    - `GET /api/admin/audit` → list of audit dicts.

- [ ] **Step 1: Write the failing tests**

`tests/web/test_logs.py`:
```python
import logging

from web.logs import RedactTokens


def test_redacts_tokens():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1,
                            "url %s and access_token=abcDEF123456", ("?request_token=XYZ789abc&a=1",), None)
    assert RedactTokens().filter(rec) is True
    msg = rec.getMessage()
    assert "XYZ789abc" not in msg and "abcDEF123456" not in msg
    assert "request_token=***" in msg and "access_token=***" in msg
```

`tests/web/test_api.py`:
```python
import io
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.web.conftest import SHEET
from tests.web.fakes import FakeKite
from web.app import create_app
from web.settings import Settings

PW = "correct horse battery"


def build(tmp_path, extra=None):
    fk = FakeKite()
    fk.sessions["rt1"] = ("acc1", "AB1234")
    fk.valid["acc1"] = "AB1234"
    env = {"KITE_API_KEY": "key", "KITE_API_SECRET": "secret", "KITE_ALLOWED_USER_IDS": "AB1234",
           "DATA_DIR": str(tmp_path), "SEED_FUNDS_PATH": str(SHEET), **(extra or {})}
    app = create_app(Settings.from_env(env),
                     kite_kwargs=dict(kite_factory=fk.kite_factory, client_factory=fk.client_factory,
                                      feed_factory=fk.feed_factory, run_in_thread=lambda fn: fn()),
                     start_background=False)
    return app, fk


@pytest.fixture
def env(tmp_path):
    app, fk = build(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        yield SimpleNamespace(client=client, ctx=app.state.ctx, fk=fk)


def login(env, username="admin"):
    env.ctx.auth.create_admin(username, PW)
    r = env.client.post("/api/admin/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["csrf"]


def state_of(url):
    return parse_qs(urlparse(url).query)["redirect_params"][0].split("=", 1)[1]


# ---------- public ----------
def test_healthz_rows_status(env):
    assert env.client.get("/healthz").json() == {"ok": True}
    rows = env.client.get("/api/rows").json()
    assert len(rows) == 130 and all("etfs" not in r and "index_funds" not in r for r in rows)
    st = env.client.get("/api/status").json()
    assert st["type"] == "status" and st["state"] == "offline"


def test_index_page(env):
    r = env.client.get("/")
    assert r.status_code == 200 and "NSE Index Screener" in r.text


def test_static_no_cache(env):
    r = env.client.get("/static/admin.html")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and "etag" in r.headers


def test_websocket_sends_status(env):
    with env.client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "status"
        assert env.ctx.broadcaster.client_count == 1


# ---------- auth ----------
ADMIN_ENDPOINTS = [
    ("get", "/api/admin/me"), ("get", "/api/admin/status"), ("get", "/api/admin/funds"),
    ("get", "/api/admin/audit"), ("post", "/api/admin/logout"), ("post", "/api/admin/kite/start"),
    ("post", "/api/admin/kite/token"), ("post", "/api/admin/funds/preview"),
    ("post", "/api/admin/funds/commit"), ("post", "/api/admin/funds/rollback"),
]


@pytest.mark.parametrize("method,path", ADMIN_ENDPOINTS)
def test_admin_endpoints_require_session(env, method, path):
    assert getattr(env.client, method)(path).status_code == 401


@pytest.mark.parametrize("path", [p for m, p in ADMIN_ENDPOINTS if m == "post"])
def test_admin_posts_require_csrf(env, path):
    login(env)
    assert env.client.post(path, headers={"X-CSRF-Token": "wrong"}).status_code == 403


def test_admin_page_noindex(env):
    r = env.client.get("/admin")
    assert r.status_code == 200 and r.headers["x-robots-tag"] == "noindex, nofollow"


def test_login_flow_and_cookie(env):
    csrf = login(env)
    cookie = env.client.cookies.get("__Host-sid")
    assert cookie
    me = env.client.get("/api/admin/me").json()
    assert me == {"username": "admin", "csrf": csrf}
    events = [a["event"] for a in env.client.get("/api/admin/audit").json()]
    assert "login_ok" in events


def test_login_failure_audited(env):
    env.ctx.auth.create_admin("admin", PW)
    r = env.client.post("/api/admin/login", json={"username": "admin", "password": "wrong password!!"})
    assert r.status_code == 401 and "Invalid username or password" in r.json()["detail"]
    assert env.ctx.db.recent_audit(1)[0]["event"] == "login_fail"


def test_login_rate_limited(env):
    for _ in range(10):
        env.client.post("/api/admin/login", json={"username": "x", "password": "y"})
    assert env.client.post("/api/admin/login", json={"username": "x", "password": "y"}).status_code == 429


def test_logout(env):
    csrf = login(env)
    assert env.client.post("/api/admin/logout", headers={"X-CSRF-Token": csrf}).json() == {"ok": True}
    assert env.client.get("/api/admin/me").status_code == 401


# ---------- kite ----------
def test_kite_connect_via_callback(env):
    csrf = login(env)
    url = env.client.post("/api/admin/kite/start", headers={"X-CSRF-Token": csrf}).json()["url"]
    r = env.client.get(f"/admin/kite/callback?request_token=rt1&action=login&status=success&state={state_of(url)}",
                       follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?kite=connected"
    st = env.client.get("/api/admin/status").json()
    assert st["kite"]["connected"] and st["kite"]["kite_user_id"] == "AB1234"
    # reused state is rejected
    r = env.client.get(f"/admin/kite/callback?request_token=rt1&status=success&state={state_of(url)}",
                       follow_redirects=False)
    assert r.headers["location"] == "/admin?kite=error&reason=bad_state"


def test_kite_callback_without_session(env):
    r = env.client.get("/admin/kite/callback?request_token=rt1&status=success&state=x", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?kite=error&reason=signed_out"


def test_kite_callback_cancelled(env):
    login(env)
    r = env.client.get("/admin/kite/callback?status=error&state=x", follow_redirects=False)
    assert r.headers["location"] == "/admin?kite=error&reason=cancelled"


def test_kite_paste_token(env):
    csrf = login(env)
    r = env.client.post("/api/admin/kite/token", json={"token": "acc1"}, headers={"X-CSRF-Token": csrf})
    assert r.json() == {"ok": True, "kite_user_id": "AB1234"}
    r = env.client.post("/api/admin/kite/token", json={"token": "bad"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "not accepted" in r.json()["detail"]


# ---------- funds ----------
def test_funds_seeded(env):
    login(env)
    f = env.client.get("/api/admin/funds").json()
    assert f["as_of"] == "31 Oct 2026" and len(f["indices"]) == 130
    assert f["indices"]["NIFTY 50"]["etfs"][0] == {"rank": 1, "name": "SBI Nifty 50 ETF", "aum_cr": 203017.0}


def test_upload_preview_commit_rollback(env):
    csrf = login(env)
    h = {"X-CSRF-Token": csrf}
    files = {"file": ("s.xlsx", SHEET.read_bytes(),
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    p = env.client.post("/api/admin/funds/preview", files=files, headers=h).json()
    assert p["ok"] and p["index_count"] == 130 and p["fund_count"] == 315 and p["as_of"] == "31 Oct 2026"
    r = env.client.post("/api/admin/funds/commit", json={"upload_id": p["upload_id"]}, headers=h)
    assert r.json() == {"ok": True, "as_of": "31 Oct 2026"}
    assert env.client.post("/api/admin/funds/commit", json={"upload_id": p["upload_id"]},
                           headers=h).status_code == 400   # single use
    assert env.client.get("/api/admin/status").json()["has_previous_funds"] is True
    assert env.client.post("/api/admin/funds/rollback", headers=h).json()["ok"] is True
    assert env.client.post("/api/admin/funds/rollback", headers=h).status_code == 400
    events = [a["event"] for a in env.client.get("/api/admin/audit").json()]
    assert "funds_upload" in events and "funds_rollback" in events


def test_upload_bad_file(env):
    csrf = login(env)
    r = env.client.post("/api/admin/funds/preview", files={"file": ("x.xlsx", b"hello", "text/plain")},
                        headers={"X-CSRF-Token": csrf})
    assert r.status_code == 422 and r.json() == {"ok": False, "errors": ["Not an .xlsx file"]}


# ---------- prod hardening ----------
def test_prod_disables_docs_and_checks_ws_origin(tmp_path):
    app, _ = build(tmp_path, {"ENV": "prod", "TOKEN_ENC_KEY": Fernet.generate_key().decode(),
                              "PUBLIC_ORIGIN": "https://indices.example.com"})
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
                ws.receive_json()
        with client.websocket_connect("/ws", headers={"origin": "https://indices.example.com"}) as ws:
            assert ws.receive_json()["type"] == "status"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/web/test_api.py tests/web/test_logs.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'web.app'` / `'web.logs'`.

- [ ] **Step 3: Implement `web/logs.py`**

```python
"""Logging setup. Kite tokens must never reach the logs."""
import logging
import re


class RedactTokens(logging.Filter):
    _rx = re.compile(r"((?:access|request)_token['\"]?\s*[=:]\s*['\"]?)[A-Za-z0-9]+")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = self._rx.sub(r"\1***", msg)
        if redacted != msg:
            record.msg, record.args = redacted, ()
        return True


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactTokens())
```

- [ ] **Step 4: Implement `web/deps.py`**

```python
"""Shared app state and FastAPI dependencies."""
from dataclasses import dataclass, field

from fastapi import HTTPException, Request

from web.auth import AuthService, Session

SESSION_COOKIE = "__Host-sid"


@dataclass
class AppState:
    settings: object
    universe: list
    service: object
    db: object
    auth: AuthService
    funds: object
    broadcaster: object
    kite: object
    jobs: object
    login_limiter: object
    pending_uploads: dict = field(default_factory=dict)


def get_ctx(request: Request) -> AppState:
    return request.app.state.ctx


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def require_admin(request: Request) -> Session:
    session = get_ctx(request).auth.get_session(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise HTTPException(status_code=401, detail="Please sign in")
    return session


def require_csrf(request: Request) -> Session:
    session = require_admin(request)
    if not AuthService.check_csrf(session, request.headers.get("X-CSRF-Token")):
        raise HTTPException(status_code=403, detail="Security check failed - reload the page and try again")
    return session
```

- [ ] **Step 5: Implement `web/routes_public.py`**

```python
"""Public pages, data API and the viewer WebSocket."""
import asyncio
from pathlib import Path

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from web.broadcaster import CLOSE
from web.deps import get_ctx

STATIC = Path(__file__).resolve().parent / "static"
router = APIRouter()


@router.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/healthz")
async def healthz():
    return {"ok": True}


@router.get("/api/rows")
async def rows(request: Request):
    return JSONResponse(get_ctx(request).broadcaster.snapshot())


@router.get("/api/status")
async def status(request: Request):
    return get_ctx(request).broadcaster.status


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    ctx = ws.app.state.ctx
    if ctx.settings.is_prod and ws.headers.get("origin") != ctx.settings.public_origin:
        await ws.close(code=1008)
        return
    await ws.accept()
    bc = ctx.broadcaster
    client = bc.register()

    async def pump():
        try:
            await ws.send_json(bc.status)
            while True:
                msg = await client.queue.get()
                if msg is CLOSE:
                    await ws.close(code=1013)
                    return
                await ws.send_json(msg)
        except Exception:  # noqa: BLE001 - socket gone; the finally block cleans up
            return

    async def receive():
        try:
            while True:
                await ws.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            return

    tasks = {asyncio.create_task(pump()), asyncio.create_task(receive())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        bc.unregister(client)
```

- [ ] **Step 6: Implement `web/routes_admin.py`**

```python
"""Admin pages and API. Everything except /admin and /api/admin/login needs a session;
every POST also needs the X-CSRF-Token header."""
import asyncio
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from web.auth import AuthError, Session
from web.deps import SESSION_COOKIE, client_ip, get_ctx, require_admin, require_csrf
from web.funds import MAX_UPLOAD_BYTES, SheetError, diff_snapshots, parse_sheet
from web.kite_session import KiteLoginError

STATIC = Path(__file__).resolve().parent / "static"
UPLOAD_TTL_S = 15 * 60
NOINDEX = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-cache"}
router = APIRouter()


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class TokenBody(BaseModel):
    token: str = Field(min_length=1, max_length=2048)


class CommitBody(BaseModel):
    upload_id: str = Field(max_length=64)


@router.get("/admin", include_in_schema=False)
async def admin_page():
    return FileResponse(STATIC / "admin.html", headers=NOINDEX)


@router.post("/api/admin/login")
def login(body: LoginBody, request: Request, response: Response):
    ctx, ip = get_ctx(request), client_ip(request)
    if not ctx.login_limiter.allow(ip):
        raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute and try again.")
    try:
        s = ctx.auth.login(body.username, body.password, ip, request.headers.get("user-agent", ""))
    except AuthError as e:
        ctx.db.audit("login_fail", body.username[:64], ip)
        raise HTTPException(status_code=401, detail=str(e)) from e
    ctx.db.audit("login_ok", s.username, ip)
    response.set_cookie(SESSION_COOKIE, s.id, max_age=12 * 3600, path="/", secure=True, httponly=True,
                        samesite="lax")
    return {"username": s.username, "csrf": s.csrf}


@router.post("/api/admin/logout")
def logout(request: Request, response: Response, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    ctx.auth.logout(s.id)
    ctx.db.audit("logout", s.username, client_ip(request))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/api/admin/me")
def me(s: Session = Depends(require_admin)):
    return {"username": s.username, "csrf": s.csrf}


@router.get("/api/admin/status")
def admin_status(request: Request, s: Session = Depends(require_admin)):
    ctx = get_ctx(request)
    current = ctx.funds.current()
    return {"kite": ctx.kite.status(), "viewers": ctx.broadcaster.client_count,
            "funds_as_of": current.as_of if current else None, "has_previous_funds": ctx.funds.has_previous()}


@router.post("/api/admin/kite/start")
def kite_start(request: Request, s: Session = Depends(require_csrf)):
    try:
        return {"url": get_ctx(request).kite.start_login(s.admin_id)}
    except KiteLoginError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/admin/kite/callback", include_in_schema=False)
def kite_callback(request: Request, request_token: str = "", state: str = "", status: str = ""):
    ctx, ip = get_ctx(request), client_ip(request)
    s = ctx.auth.get_session(request.cookies.get(SESSION_COOKIE))
    if s is None:
        return RedirectResponse("/admin?kite=error&reason=signed_out", status_code=303)
    if status != "success":
        return RedirectResponse("/admin?kite=error&reason=cancelled", status_code=303)
    try:
        user_id = ctx.kite.complete_login(s.admin_id, request_token[:64], state[:64])
    except KiteLoginError as e:
        ctx.db.audit("kite_connect_rejected", s.username, ip, e.code)
        return RedirectResponse(f"/admin?kite=error&reason={e.code}", status_code=303)
    ctx.db.audit("kite_connect_ok", s.username, ip, user_id)
    return RedirectResponse("/admin?kite=connected", status_code=303)


@router.post("/api/admin/kite/token")
def kite_token(body: TokenBody, request: Request, s: Session = Depends(require_csrf)):
    ctx, ip = get_ctx(request), client_ip(request)
    try:
        user_id = ctx.kite.connect_pasted(body.token)
    except KiteLoginError as e:
        ctx.db.audit("kite_connect_rejected", s.username, ip, e.code)
        raise HTTPException(status_code=400, detail=str(e)) from e
    ctx.db.audit("kite_connect_ok", s.username, ip, f"{user_id} (pasted)")
    return {"ok": True, "kite_user_id": user_id}


@router.get("/api/admin/funds")
def funds(request: Request, s: Session = Depends(require_admin)):
    current = get_ctx(request).funds.current()
    return current.to_payload() if current else {"as_of": None, "indices": {}}


@router.post("/api/admin/funds/preview")
async def funds_preview(request: Request, file: UploadFile = File(...), s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        snap = await asyncio.to_thread(parse_sheet, data, ctx.universe)
    except SheetError as e:
        return JSONResponse({"ok": False, "errors": e.errors}, status_code=422)
    now = time.monotonic()
    for key in [k for k, v in ctx.pending_uploads.items() if now - v[1] > UPLOAD_TTL_S]:
        ctx.pending_uploads.pop(key, None)
    upload_id = secrets.token_urlsafe(16)
    ctx.pending_uploads[upload_id] = (s.admin_id, now, snap)
    return {"ok": True, "upload_id": upload_id, "as_of": snap.as_of, "index_count": len(snap.indices),
            "fund_count": snap.fund_count(), "warnings": snap.warnings,
            "changes": diff_snapshots(ctx.funds.current(), snap)}


@router.post("/api/admin/funds/commit")
def funds_commit(body: CommitBody, request: Request, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    entry = ctx.pending_uploads.pop(body.upload_id, None)
    if entry is None or entry[0] != s.admin_id or time.monotonic() - entry[1] > UPLOAD_TTL_S:
        raise HTTPException(status_code=400, detail="This upload expired - choose the file again")
    snap = entry[2]
    ctx.funds.save(snap, s.username)
    ctx.db.audit("funds_upload", s.username, client_ip(request), f"as of {snap.as_of}")
    return {"ok": True, "as_of": snap.as_of}


@router.post("/api/admin/funds/rollback")
def funds_rollback(request: Request, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    if not ctx.funds.rollback():
        raise HTTPException(status_code=400, detail="There is no previous version to roll back to")
    as_of = ctx.funds.current().as_of
    ctx.db.audit("funds_rollback", s.username, client_ip(request), f"now as of {as_of}")
    return {"ok": True, "as_of": as_of}


@router.get("/api/admin/audit")
def audit(request: Request, s: Session = Depends(require_admin)):
    return get_ctx(request).db.recent_audit(50)
```

- [ ] **Step 7: Implement `web/app.py`**

```python
"""Builds the FastAPI app and wires all services together."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from screener.core.amfi_client import fetch_nav_bars
from screener.core.config import now_ist
from screener.core.db import BarStore
from screener.core.service import ScreenerService
from screener.core.universe import load_universe
from web import routes_admin, routes_public
from web.alerts import Alerts
from web.auth import AuthService, LoginRateLimiter
from web.broadcaster import Broadcaster
from web.db import Database
from web.deps import AppState
from web.fake_feed import FakeFeed
from web.funds import FundsStore, SheetError
from web.jobs import Jobs
from web.kite_session import KiteSessionManager
from web.rows import make_row_builder
from web.settings import Settings

log = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent / "static"


class NoCacheStaticFiles(StaticFiles):
    """Browsers revalidate every time (ETag -> 304), so a deploy is visible immediately."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(settings: Settings, *, kite_kwargs: Optional[dict] = None,
               start_background: bool = True) -> FastAPI:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    universe = load_universe()
    store = BarStore(settings.data_dir / "screener.db")
    service = ScreenerService(universe, store)
    db = Database(settings.data_dir / "app.db")
    auth = AuthService(db)
    funds = FundsStore(db)
    broadcaster = Broadcaster(make_row_builder(service), now_str=lambda: now_ist().strftime("%H:%M:%S"))
    kite = KiteSessionManager(settings, db, service, broadcaster, settings.fernet(), **(kite_kwargs or {}))
    alerts = Alerts(settings.alert_sns_topic_arn, settings.aws_region)
    nav_cache = settings.data_dir / "nav_cache"
    jobs = Jobs(service, kite, auth, alerts, amfi_fetch=lambda code: fetch_nav_bars(code, nav_cache),
                on_data_changed=broadcaster.mark_all)
    ctx = AppState(settings, universe, service, db, auth, funds, broadcaster, kite, jobs, LoginRateLimiter())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        broadcaster.start(loop)
        kite.attach_loop(loop)
        try:
            if funds.seed_if_empty(settings.seed_funds_path, universe):
                log.info("Seeded fund data from %s", settings.seed_funds_path)
        except SheetError as e:
            log.error("Seed fund sheet is invalid: %s", e.errors[:3])
        tasks = [asyncio.create_task(broadcaster.run())]
        if settings.fake_feed:
            kite.start_fake(FakeFeed)
        if start_background:
            tasks.append(asyncio.create_task(jobs.run()))
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            kite.stop()
            store.close()
            db.close()

    app = FastAPI(title="NSE Index Screener", lifespan=lifespan,
                  docs_url=None if settings.is_prod else "/docs", redoc_url=None,
                  openapi_url=None if settings.is_prod else "/openapi.json")
    app.state.ctx = ctx

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Something went wrong. Please try again."}, status_code=500)

    app.include_router(routes_public.router)
    app.include_router(routes_admin.router)
    app.mount("/static", NoCacheStaticFiles(directory=str(STATIC)), name="static")
    return app
```

- [ ] **Step 8: Rewrite `web/server.py` and add the admin page placeholder**

`web/server.py` (replace whole file):
```python
"""ASGI entry point: `uvicorn web.server:app`. All configuration comes from environment variables
(see web/settings.py and deploy/env.example)."""
from web.app import create_app
from web.logs import configure_logging
from web.settings import Settings

configure_logging()
app = create_app(Settings.from_env())
```

`web/static/admin.html` (temporary; Task 9 replaces it):
```html
<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>Admin · NSE Index Screener</title></head>
<body><p>Admin page is being built.</p></body></html>
```

Delete the old test: `git rm tests/test_web.py`

- [ ] **Step 9: Run the full suite**

Run: `python3 -m pytest -q -m "not live"`
Expected: all pass (103 − 3 removed old web tests + all new web tests). Investigate any failure before continuing.

- [ ] **Step 10: Manual smoke run**

Run: `FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000` then in another shell `curl -s localhost:8000/healthz` and `curl -s localhost:8000/api/status`.
Expected: `{"ok":true}` and a status with `"state":"live"` within a few seconds. Stop the server. Add `.devdata/` to `.gitignore`.

- [ ] **Step 11: Commit**

```bash
echo ".devdata/" >> .gitignore
git add .gitignore web/ tests/web/test_api.py tests/web/test_logs.py
git commit -m "feat(web): app factory with secured admin API, Kite callback, uploads and WS origin check

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Public front-end (shared module, CSS, public page)

**Files:**
- Create: `web/static/app.css`, `web/static/app.js`, `web/static/public.js`, `tests/web/test_static.py`
- Rewrite: `web/static/index.html`

**Interfaces:**
- Consumes: `GET /api/rows`, `GET /api/status`, `WS /ws` messages (`status` and `quotes` types, Task 4/7).
- Produces (ES module `/static/app.js`): `PERIODS`, `el(tag, attrs, ...children) -> HTMLElement`, `fmtPct(val) -> {text, cls}`, `initTheme()`, `setStatus(state, message, updatedAt?)`, `createScreener({mount, onRowClick?}) -> {getRow(id), onUpdate(fn)}`.
- DOM ids expected on every page: `statusDot`, `statusText`, `lastUpdated`, `themeToggleBtn`, `offlineBanner`.
- CSS classes used by Task 9: `card`, `cards`, `btn`, `btn-primary`, `btn-block`, `input`, `muted`, `pos`, `neg`, `mono`, `small`, `notice`, `notice-ok`, `notice-error`, `panel`, `panel-head`, `backdrop`, `stats`, `stat`, `stat-label`, `stat-value`, `fund-section`, `fund-list`, `fund-name`, `fund-aum`, `facts`, `preview`, `audit`, `login-wrap`, `login-card`, `error-text`, `admin-main`, `row-gap`, `big`, `paste`.

- [ ] **Step 1: Write the failing static-hygiene test**

`tests/web/test_static.py`:
```python
import re

from tests.web.conftest import REPO

STATIC = REPO / "web" / "static"
PAGES = ["index.html", "admin.html"]


def test_pages_have_no_inline_style_or_script():
    for name in PAGES:
        html = (STATIC / name).read_text(encoding="utf-8")
        assert "style=" not in html, f"{name} has a style attribute"
        assert "<style" not in html, f"{name} has a <style> block"
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S):
            assert 'src="' in m.group(1) and not m.group(2).strip(), f"{name} has an inline script"
        assert "cdn.tailwindcss.com" not in html


def test_pages_use_local_assets():
    for name in PAGES:
        html = (STATIC / name).read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/static/app.css">' in html
        assert 'type="module"' in html


def test_js_never_uses_innerhtml():
    for js in STATIC.glob("*.js"):
        assert "innerHTML" not in js.read_text(encoding="utf-8"), f"{js.name} uses innerHTML"
```

Run: `python3 -m pytest tests/web/test_static.py -q`
Expected: FAIL (current `index.html` has inline styles/scripts; `admin.html` placeholder has no stylesheet).

- [ ] **Step 2: Write `web/static/app.css`**

```css
/* NSE Index Screener - all styles. No inline styles anywhere (CSP style-src 'self'). */
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }

:root {
  --bg-app: #1e222d; --bg-header: #1e222d; --bg-panel: #161820; --border-panel: #2a2f3d;
  --border-cell: #252a36; --bg-row-even: #161820; --bg-row-odd: #1c202a; --bg-row-hover: #262c3b;
  --bg-th: #212530; --bg-th-hover: #2a303e; --text-th: #94a3b8; --text-body: #e2e8f0;
  --text-title: #f8fafc; --text-muted: #8b949e; --bg-input: #282d3b; --border-input: #3b4254;
  --bg-tab-container: #161820; --tab-active-bg: #252a37; --tab-active-text: #38bdf8;
  --tab-inactive-text: #94a3b8; --btn-bg: #282d3b; --btn-hover: #363e4f; --btn-border: #3d4659;
  --btn-text: #f1f5f9; --primary: #0ea5e9; --primary-hover: #38bdf8; --color-pos: #22c55e;
  --color-neg: #ef4444; --color-zero: #8b949e; --badge-bg: #1e293b; --badge-border: #334155;
  --banner-bg: #3b2f12; --banner-text: #fcd34d; --shadow: 0 10px 30px rgba(0,0,0,.35);
}
body.light-mode {
  --bg-app: #f4f6f8; --bg-header: #ffffff; --bg-panel: #ffffff; --border-panel: #cbd5e1;
  --border-cell: #e2e8f0; --bg-row-even: #ffffff; --bg-row-odd: #f8fafc; --bg-row-hover: #edf2f7;
  --bg-th: #e2e8f0; --bg-th-hover: #d5dde6; --text-th: #1e293b; --text-body: #334155;
  --text-title: #0f172a; --text-muted: #64748b; --bg-input: #ffffff; --border-input: #cbd5e1;
  --bg-tab-container: #e2e8f0; --tab-active-bg: #0284c7; --tab-active-text: #ffffff;
  --tab-inactive-text: #334155; --btn-bg: #f8fafc; --btn-hover: #f1f5f9; --btn-border: #cbd5e1;
  --btn-text: #1e293b; --primary: #0284c7; --primary-hover: #0369a1; --color-pos: #16a34a;
  --color-neg: #dc2626; --color-zero: #64748b; --badge-bg: #f1f5f9; --badge-border: #cbd5e1;
  --banner-bg: #fef3c7; --banner-text: #92400e; --shadow: 0 10px 30px rgba(15,23,42,.15);
}

html, body { margin: 0; }
body {
  min-height: 100vh; display: flex; flex-direction: column; background: var(--bg-app);
  color: var(--text-body); font: 15px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
  "Helvetica Neue", Arial, sans-serif;
}
h1, h2, h3 { color: var(--text-title); margin: 0; }
h2 { font-size: 1rem; }
h3 { font-size: .85rem; text-transform: uppercase; letter-spacing: .04em; color: var(--text-muted); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.muted { color: var(--color-zero); }
.small { font-size: .8rem; }
.pos { color: var(--color-pos); font-weight: 500; }
.neg { color: var(--color-neg); font-weight: 500; }
.big { font-size: 1.15rem; font-weight: 600; margin: .25rem 0; }

/* header */
.header-bar {
  position: sticky; top: 0; z-index: 30; display: flex; flex-wrap: wrap; align-items: center;
  justify-content: space-between; gap: 12px; padding: 12px 16px; background: var(--bg-header);
  border-bottom: 1px solid var(--border-panel);
}
.brand { display: flex; align-items: center; gap: 10px; }
.logo {
  width: 36px; height: 36px; border-radius: 8px; display: flex; align-items: center; justify-content: center;
  font-weight: 700; color: var(--primary); border: 1px solid var(--primary); font-size: .8rem;
}
.title { font-size: 1.05rem; }
.header-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: .9rem; }
.badge {
  display: inline-flex; align-items: center; gap: 8px; padding: 5px 12px; border-radius: 999px;
  background: var(--badge-bg); border: 1px solid var(--badge-border);
}
.status-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.dot-live { background: #34d399; }
.dot-wait { background: #facc15; }
.dot-off { background: #f43f5e; }
.updated { color: var(--text-muted); }
.updated .mono { color: var(--text-title); }

/* controls */
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 6px; padding: 8px 14px;
  border-radius: 6px; border: 1px solid var(--btn-border); background: var(--btn-bg); color: var(--btn-text);
  font: inherit; font-weight: 500; cursor: pointer;
}
.btn:hover { background: var(--btn-hover); }
.btn:disabled { opacity: .6; cursor: not-allowed; }
.btn-primary { background: var(--primary); border-color: var(--primary); color: #fff; }
.btn-primary:hover { background: var(--primary-hover); }
.btn-block { width: 100%; }
.input {
  width: 100%; padding: 8px 12px; border-radius: 6px; border: 1px solid var(--border-input);
  background: var(--bg-input); color: var(--text-title); font: inherit;
}
.input:focus { outline: 2px solid var(--primary); outline-offset: 0; }
.btn:focus-visible, .tab-btn:focus-visible, tr.row-clickable:focus-visible {
  outline: 2px solid var(--primary); outline-offset: -2px;
}

/* banners / notices */
.banner { padding: 10px 16px; background: var(--banner-bg); color: var(--banner-text); font-size: .9rem; }
.notice { margin: 12px 16px 0; padding: 10px 14px; border-radius: 6px; border: 1px solid var(--border-panel); }
.notice-ok { border-color: var(--color-pos); color: var(--color-pos); }
.notice-error { border-color: var(--color-neg); color: var(--color-neg); }
.error-text { color: var(--color-neg); min-height: 1.2em; margin: 0; font-size: .9rem; }

/* screener */
.main { flex: 1; padding: 16px; }
.filter-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  margin-bottom: 12px;
}
.tabs {
  display: flex; flex-wrap: wrap; gap: 4px; padding: 4px; border-radius: 8px;
  background: var(--bg-tab-container); border: 1px solid var(--border-panel);
}
.tab-btn {
  padding: 7px 14px; border-radius: 6px; border: 0; background: transparent; color: var(--tab-inactive-text);
  font: inherit; font-size: .88rem; font-weight: 500; cursor: pointer;
}
.tab-btn.active { background: var(--tab-active-bg); color: var(--tab-active-text); font-weight: 600; }
.search { max-width: 360px; flex: 1 1 220px; }
.table-wrap {
  overflow-x: auto; border-radius: 8px; border: 1px solid var(--border-panel); background: var(--bg-panel);
}
table.screener { width: 100%; border-collapse: collapse; font-size: .88rem; }
.th {
  position: sticky; top: 0; height: 42px; padding: 0 12px; text-align: left; white-space: nowrap;
  background: var(--bg-th); color: var(--text-th); font-size: .72rem; text-transform: uppercase;
  letter-spacing: .05em; font-weight: 700; cursor: pointer; user-select: none;
  border-bottom: 2px solid var(--border-panel); border-right: 1px solid var(--border-panel);
}
.th:hover { background: var(--bg-th-hover); }
.td { padding: 9px 12px; border-bottom: 1px solid var(--border-cell); border-right: 1px solid var(--border-cell); }
.num { text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; white-space: nowrap; }
.cell-name { color: var(--text-title); font-weight: 500; min-width: 200px; }
.cell-category { color: var(--text-muted); white-space: nowrap; }
.nav-tag { color: var(--text-muted); font-size: .75rem; font-weight: 400; }
.row-even { background: var(--bg-row-even); }
.row-odd { background: var(--bg-row-odd); }
tr.row-even:hover, tr.row-odd:hover { background: var(--bg-row-hover); }
tr.row-clickable { cursor: pointer; }
tr.row-clickable .cell-name::after { content: " ▸"; color: var(--text-muted); }
@keyframes flashUp { from { background: rgba(34,197,94,.35); } to { background: transparent; } }
@keyframes flashDown { from { background: rgba(239,68,68,.35); } to { background: transparent; } }
.flash-up { animation: flashUp .9s ease-out; }
.flash-down { animation: flashDown .9s ease-out; }
.footer-bar {
  display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; padding: 10px 2px;
  color: var(--text-muted); font-size: .78rem;
}

/* admin */
.admin-main { flex: 1; padding: 16px; display: flex; flex-direction: column; gap: 16px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
.card {
  background: var(--bg-panel); border: 1px solid var(--border-panel); border-radius: 10px; padding: 16px;
  display: flex; flex-direction: column; gap: 10px;
}
.card form { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 6px 14px; margin: 0; }
.facts dt { color: var(--text-muted); }
.facts dd { margin: 0; color: var(--text-title); }
.paste summary { cursor: pointer; color: var(--text-muted); font-size: .85rem; }
.paste form { margin-top: 8px; }
.preview { border: 1px dashed var(--border-panel); border-radius: 6px; padding: 10px; font-size: .88rem; }
.preview ul { margin: 6px 0 0; padding-left: 18px; }
.row-gap { display: flex; flex-wrap: wrap; gap: 8px; }
.audit { margin: 0; padding-left: 18px; font-size: .85rem; max-height: 260px; overflow-y: auto; }
.audit li { padding: 2px 0; }
.login-wrap { flex: 1; display: flex; align-items: center; justify-content: center; padding: 16px; }
.login-card { width: 100%; max-width: 380px; }
.login-card label { display: flex; flex-direction: column; gap: 4px; font-size: .9rem; }

/* side panel */
.backdrop { position: fixed; inset: 0; z-index: 40; background: rgba(0,0,0,.45); }
.panel {
  position: fixed; top: 0; right: 0; bottom: 0; z-index: 50; width: 420px; max-width: 100%;
  overflow-y: auto; background: var(--bg-header); border-left: 1px solid var(--border-panel);
  box-shadow: var(--shadow); padding: 16px; display: flex; flex-direction: column; gap: 16px;
  animation: slideIn .18s ease-out;
}
@keyframes slideIn { from { transform: translateX(24px); opacity: 0; } to { transform: none; opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .panel, .flash-up, .flash-down { animation: none; } }
.panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.panel-head p { margin: 2px 0 0; }
.stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
.stat {
  display: flex; flex-direction: column; gap: 2px; padding: 8px; border-radius: 6px;
  background: var(--bg-panel); border: 1px solid var(--border-panel);
}
.stat-label { font-size: .72rem; color: var(--text-muted); text-transform: uppercase; }
.stat-value { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.fund-section { display: flex; flex-direction: column; gap: 6px; }
.fund-section p { margin: 0; }
.fund-list { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 6px; }
.fund-list li { padding-left: 2px; }
.fund-list li > span { display: flex; justify-content: space-between; gap: 12px; }
.fund-name { color: var(--text-title); }
.fund-aum { white-space: nowrap; color: var(--text-muted); }

@media (max-width: 640px) {
  .header-bar, .main, .admin-main { padding-left: 12px; padding-right: 12px; }
  .updated { display: none; }
  .panel { width: 100%; border-left: 0; }
}
```

Note: `.fund-list li > span` wraps name + AUM — Task 9's `fundSection` builds `li > span > [span.fund-name, span.fund-aum]`.

- [ ] **Step 3: Write `web/static/app.js`**

```javascript
// Shared screener UI: theme, status badge, returns table (tabs, search, sort) and live updates.
export const PERIODS = ["7D", "15D", "1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y"];
const TABS = ["All", "Broad Market", "Sector", "Thematic", "Strategy / Factor", "Debt"];
const COLUMNS = [["category", "Category"], ["name", "Index"], ["gap", "Gap %"], ["day", "Day %"],
  ...PERIODS.map((p) => [p, p])];
const VALUE_COLS = ["gap", "day", ...PERIODS];
const EQUITY_NOTE = "Price index returns from Kite (excluding dividends). 1Y and shorter are plain returns; 2Y, 3Y and 5Y are annualised (CAGR).";
const DEBT_NOTE = "Rows marked '· NAV' use the tracking fund's NAV (previous business day) and have no Gap %. Bharat Bond, 10 Yr and 8-13 Yr G-Sec rows are live from Kite.";

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) if (child !== null && child !== undefined) node.append(child);
  return node;
}

export function fmtPct(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return { text: "—", cls: "muted" };
  if (Math.abs(val) < 0.00005) return { text: "0.00%", cls: "muted" };
  const pct = (val * 100).toFixed(2);
  return val > 0 ? { text: `+${pct}%`, cls: "pos" } : { text: `${pct}%`, cls: "neg" };
}

function setPct(cell, val) {
  const f = fmtPct(val);
  cell.textContent = f.text;
  cell.className = `td num ${f.cls}`;
}

export function initTheme() {
  const btn = document.getElementById("themeToggleBtn");
  let theme = "dark";
  try { theme = localStorage.getItem("screener_theme") || "dark"; } catch { /* storage blocked */ }
  const apply = (t) => {
    theme = t;
    try { localStorage.setItem("screener_theme", t); } catch { /* storage blocked */ }
    document.body.classList.toggle("light-mode", t === "light");
    if (btn) btn.textContent = t === "light" ? "🌙 Dark" : "☀️ Light";
  };
  if (btn) btn.addEventListener("click", () => apply(theme === "light" ? "dark" : "light"));
  apply(theme);
}

export function setStatus(state, message, updatedAt) {
  const dot = document.getElementById("statusDot");
  const text = document.getElementById("statusText");
  const banner = document.getElementById("offlineBanner");
  if (text) text.textContent = message || state;
  if (dot) {
    const cls = state === "live" ? "dot-live" : (state === "busy" || state === "reconnecting") ? "dot-wait" : "dot-off";
    dot.className = `status-dot ${cls}`;
  }
  if (banner) {
    banner.hidden = state === "live";
    banner.textContent = state === "live" ? "" : (message || "Live prices are not available right now.");
  }
  if (updatedAt) {
    const u = document.getElementById("lastUpdated");
    if (u) u.textContent = updatedAt;
  }
}

export function createScreener({ mount, onRowClick = null }) {
  const state = { rows: [], byId: new Map(), tab: "All", query: "", sortCol: "1Y", sortAsc: false };
  const listeners = [];

  const tabButtons = TABS.map((t) => el("button", {
    class: "tab-btn", type: "button", role: "tab", "data-tab": t, text: t,
    onclick: () => { state.tab = t; render(); },
  }));
  const search = el("input", {
    class: "input search", type: "search", placeholder: "Search index…", "aria-label": "Search index",
    oninput: (e) => { state.query = e.target.value.trim().toLowerCase(); render(); },
  });
  const sortIcons = new Map();
  const headRow = el("tr");
  for (const [col, label] of COLUMNS) {
    const numeric = col !== "category" && col !== "name";
    const icon = el("span", { class: "sort-icon" });
    sortIcons.set(col, icon);
    headRow.append(el("th", {
      class: numeric ? "th num" : "th", scope: "col",
      onclick: () => {
        if (state.sortCol === col) state.sortAsc = !state.sortAsc;
        else { state.sortCol = col; state.sortAsc = !numeric; }
        render();
      },
    }, `${label} `, icon));
  }
  const tbody = el("tbody");
  const rowCount = el("span", { class: "mono" });
  const footNote = el("span");
  mount.replaceChildren(
    el("section", { class: "filter-bar" }, el("div", { class: "tabs", role: "tablist" }, ...tabButtons), search),
    el("div", { class: "table-wrap" }, el("table", { class: "screener" }, el("thead", {}, headRow), tbody)),
    el("footer", { class: "footer-bar" }, footNote, rowCount),
  );

  function sortValue(r, col) {
    if (col === "category") return r.category;
    if (col === "name") return r.name;
    return r.returns ? r.returns[col] : null;
  }

  function visibleRows() {
    const q = state.query;
    return state.rows.filter((r) => {
      if (state.tab === "All") { if (r.tab !== "equity") return false; }
      else if (state.tab === "Debt") { if (r.tab !== "debt") return false; }
      else if (r.category !== state.tab) return false;
      return !q || r.name.toLowerCase().includes(q) || r.id.toLowerCase().includes(q)
        || r.category.toLowerCase().includes(q);
    }).sort((a, b) => {
      const va = sortValue(a, state.sortCol);
      const vb = sortValue(b, state.sortCol);
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      if (typeof va === "string") return state.sortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
      return state.sortAsc ? va - vb : vb - va;
    });
  }

  function buildRow(r, i) {
    const tr = el("tr", { class: i % 2 ? "row-odd" : "row-even", "data-id": r.id });
    const name = el("td", { class: "td cell-name", title: r.note || "" }, r.name);
    if (r.source === "amfi") name.append(el("span", { class: "nav-tag", text: " · NAV" }));
    tr.append(el("td", { class: "td cell-category", text: r.category }), name);
    for (const col of VALUE_COLS) {
      const td = el("td", { "data-col": col });
      setPct(td, r.returns ? r.returns[col] : null);
      tr.append(td);
    }
    if (onRowClick) {
      tr.classList.add("row-clickable");
      tr.tabIndex = 0;
      tr.addEventListener("click", () => onRowClick(r.id, tr));
      tr.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onRowClick(r.id, tr); }
      });
    }
    return tr;
  }

  function render() {
    const rows = visibleRows();
    tbody.replaceChildren(...rows.map(buildRow));
    rowCount.textContent = `${rows.length} rows`;
    footNote.textContent = state.tab === "Debt" ? DEBT_NOTE : EQUITY_NOTE;
    for (const b of tabButtons) {
      const on = b.dataset.tab === state.tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    }
    sortIcons.forEach((icon, col) => {
      icon.textContent = col === state.sortCol ? (state.sortAsc ? "▲" : "▼") : "";
    });
  }

  function applyRow(row) {
    const old = state.byId.get(row.id);
    if (!old) return;
    state.rows[state.rows.indexOf(old)] = row;
    state.byId.set(row.id, row);
    const tr = tbody.querySelector(`tr[data-id="${CSS.escape(row.id)}"]`);
    if (tr) {
      for (const td of tr.querySelectorAll("td[data-col]")) {
        const col = td.dataset.col;
        const nv = row.returns ? row.returns[col] : null;
        const ov = old.returns ? old.returns[col] : null;
        setPct(td, nv);
        if (col === "day" && nv !== null && ov !== null && Math.abs(nv - ov) > 0.00005) {
          void td.offsetWidth; // restart the animation
          td.classList.add(nv > ov ? "flash-up" : "flash-down");
        }
      }
    }
    for (const fn of listeners) fn(row);
  }

  let loaded = false;
  async function load() {
    const [rowsRes, statusRes] = await Promise.all([fetch("/api/rows"), fetch("/api/status")]);
    if (!rowsRes.ok || !statusRes.ok) throw new Error("load failed");
    state.rows = await rowsRes.json();
    state.byId = new Map(state.rows.map((r) => [r.id, r]));
    const s = await statusRes.json();
    setStatus(s.state, s.message, s.updated_at);
    render();
    loaded = true;
    for (const r of state.rows) for (const fn of listeners) fn(r);
  }

  let attempt = 0;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => {
      if (!loaded || attempt > 0) load().catch(() => {});
      attempt = 0;
    };
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === "quotes") {
        for (const r of msg.rows || []) applyRow(r);
        if (msg.updated_at) {
          const u = document.getElementById("lastUpdated");
          if (u) u.textContent = msg.updated_at;
        }
      } else if (msg.type === "status") {
        setStatus(msg.state, msg.message, msg.updated_at);
      }
    };
    ws.onclose = () => {
      attempt += 1;
      const base = Math.min(30000, 1000 * 2 ** Math.min(attempt - 1, 5));
      setStatus("reconnecting", "Reconnecting…");
      setTimeout(connect, base * (0.7 + Math.random() * 0.6));
    };
  }

  render();
  load().catch(() => setStatus("error", "Could not load data - retrying")).finally(connect);
  return {
    getRow: (id) => state.byId.get(id),
    onUpdate: (fn) => { listeners.push(fn); },
  };
}
```

- [ ] **Step 4: Write `web/static/public.js` and rewrite `web/static/index.html`**

`web/static/public.js`:
```javascript
import { createScreener, initTheme } from "/static/app.js";

initTheme();
createScreener({ mount: document.getElementById("screener") });
```

`web/static/index.html` (replace whole file):
```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>NSE Index Screener</title>
  <meta name="description" content="Live returns for NSE indices.">
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="/static/app.css">
  <script type="module" src="/static/public.js"></script>
</head>
<body>
  <header class="header-bar">
    <div class="brand">
      <div class="logo">NSE</div>
      <h1 class="title">NSE Index Screener</h1>
    </div>
    <div class="header-actions">
      <div class="badge"><span id="statusDot" class="status-dot dot-wait"></span><span id="statusText">Connecting…</span></div>
      <span class="updated">Updated: <span id="lastUpdated" class="mono">—</span></span>
      <button id="themeToggleBtn" class="btn" type="button">☀️ Light</button>
    </div>
  </header>
  <div id="offlineBanner" class="banner" role="status" hidden></div>
  <main class="main"><div id="screener"></div></main>
</body>
</html>
```

- [ ] **Step 5: Run the static test for the public page**

Run: `python3 -m pytest tests/web/test_static.py -q`
Expected: `index.html` checks pass; `admin.html` still fails (placeholder) — that is fixed in Task 9. Confirm the only failures mention `admin.html`.

- [ ] **Step 6: Browser check**

Run: `FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000`, open `http://localhost:8000/`.
Expected: table with 130 rows across tabs, live "Day %" flashes, sorting and search work, theme toggles, no console errors, no CSP-relevant inline code. Check at 390 px width (devtools device mode): table scrolls horizontally, header wraps, no horizontal page scroll. Stop the server.

- [ ] **Step 7: Commit**

```bash
git add web/static/app.css web/static/app.js web/static/public.js web/static/index.html tests/web/test_static.py
git commit -m "feat(web): CSP-clean public page with shared screener module and stylesheet

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Admin page with fund side panel

**Files:**
- Rewrite: `web/static/admin.html`
- Create: `web/static/admin.js`

**Interfaces:**
- Consumes: `/static/app.js` exports (Task 8); admin API (Task 7); CSS classes listed in Task 8.
- Produces: the admin UI. No exports.

- [ ] **Step 1: Write `web/static/admin.html`**

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="robots" content="noindex, nofollow">
  <title>Admin · NSE Index Screener</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="/static/app.css">
  <script type="module" src="/static/admin.js"></script>
</head>
<body>
  <header class="header-bar">
    <div class="brand">
      <div class="logo">NSE</div>
      <h1 class="title">Index Screener · Admin</h1>
    </div>
    <div class="header-actions">
      <div class="badge"><span id="statusDot" class="status-dot dot-wait"></span><span id="statusText">Connecting…</span></div>
      <span class="updated">Updated: <span id="lastUpdated" class="mono">—</span></span>
      <button id="themeToggleBtn" class="btn" type="button">☀️ Light</button>
      <button id="logoutBtn" class="btn" type="button" hidden>Sign out</button>
    </div>
  </header>
  <div id="notice" class="notice" role="status" hidden></div>

  <main id="loginView" class="login-wrap" hidden>
    <form id="loginForm" class="card login-card">
      <h2>Admin sign in</h2>
      <label>Username<input id="loginUser" class="input" name="username" autocomplete="username" maxlength="64" required></label>
      <label>Password<input id="loginPass" class="input" name="password" type="password" autocomplete="current-password" maxlength="256" required></label>
      <p id="loginError" class="error-text" role="alert"></p>
      <button id="loginBtn" class="btn btn-primary btn-block" type="submit">Sign in</button>
    </form>
  </main>

  <main id="adminView" class="admin-main" hidden>
    <section class="cards">
      <div class="card">
        <h2>Zerodha</h2>
        <p id="kiteState" class="big">—</p>
        <p id="kiteDetail" class="muted"></p>
        <div class="row-gap"><button id="connectBtn" class="btn btn-primary" type="button">Connect Zerodha</button></div>
        <details class="paste">
          <summary>Paste token instead</summary>
          <form id="pasteForm">
            <input id="pasteInput" class="input" type="password" placeholder="Redirected address or access token" maxlength="2048" required>
            <button class="btn" type="submit">Connect</button>
          </form>
        </details>
      </div>
      <div class="card">
        <h2>Live feed</h2>
        <dl class="facts">
          <dt>Last tick</dt><dd id="lastTick" class="mono">—</dd>
          <dt>Viewers online</dt><dd id="viewers" class="mono">—</dd>
          <dt>Signed in as</dt><dd id="adminUser">—</dd>
        </dl>
      </div>
      <div class="card">
        <h2>Fund data (AUM)</h2>
        <p>As of <strong id="fundsAsOf">—</strong></p>
        <form id="uploadForm">
          <input id="fileInput" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" required>
          <button id="checkBtn" class="btn" type="submit">Check file</button>
        </form>
        <div id="uploadPreview" class="preview" hidden></div>
        <div class="row-gap">
          <button id="commitBtn" class="btn btn-primary" type="button" hidden>Confirm upload</button>
          <button id="rollbackBtn" class="btn" type="button" hidden>Roll back to previous</button>
        </div>
      </div>
    </section>
    <div id="offlineBanner" class="banner" role="status" hidden></div>
    <div id="screener"></div>
    <section class="card">
      <h2>Recent activity</h2>
      <ol id="auditList" class="audit"></ol>
    </section>
  </main>

  <div id="backdrop" class="backdrop" hidden></div>
  <aside id="panel" class="panel" role="dialog" aria-modal="true" aria-labelledby="panelTitle" hidden>
    <div class="panel-head">
      <div><h2 id="panelTitle"></h2><p id="panelCategory" class="muted"></p></div>
      <button id="panelClose" class="btn" type="button" aria-label="Close">✕</button>
    </div>
    <div id="panelReturns" class="stats"></div>
    <div id="panelBody" class="fund-section"></div>
  </aside>
</body>
</html>
```

- [ ] **Step 2: Write `web/static/admin.js`**

```javascript
// Admin page: sign-in, Zerodha connect, live status, AUM upload and the fund side panel.
import { createScreener, el, fmtPct, initTheme } from "/static/app.js";

const KITE_MESSAGES = {
  signed_out: "Your admin session ended. Sign in and click Connect Zerodha again.",
  cancelled: "Zerodha login was cancelled.",
  bad_state: "That login link expired. Click Connect Zerodha again.",
  bad_token: "Zerodha did not send a valid login token. Please try again.",
  exchange_failed: "Zerodha rejected the login (it may have expired). Click Connect Zerodha again.",
  user_not_allowed: "This Zerodha account isn't allowed for this app.",
  invalid_token: "Zerodha didn't accept the session. Please try again.",
  not_configured: "The server has no Kite API key/secret configured.",
};

const $ = (id) => document.getElementById(id);
let csrf = null;
let funds = { as_of: null, indices: {} };
let screener = null;
let statusTimer = null;
let pendingUpload = null;
let panelId = null;
let panelTrigger = null;
let noticeTimer = null;

class ApiError extends Error {
  constructor(status, message, data) { super(message); this.status = status; this.data = data; }
}

async function api(path, { method = "GET", json, form } = {}) {
  const headers = {};
  let body;
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  if (form) body = form;
  const res = await fetch(path, { method, headers, body, credentials: "same-origin" });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new ApiError(res.status, (data && data.detail) || `Request failed (${res.status})`, data);
  return data;
}

function notice(message, kind = "ok") {
  const box = $("notice");
  box.textContent = message;
  box.className = `notice ${kind === "ok" ? "notice-ok" : "notice-error"}`;
  box.hidden = false;
  clearTimeout(noticeTimer);
  if (kind === "ok") noticeTimer = setTimeout(() => { box.hidden = true; }, 8000);
}

function handleError(e) {
  if (e instanceof ApiError && e.status === 401) { showLogin("Your session ended. Please sign in again."); return; }
  notice(e.message || "Something went wrong.", "error");
}

function fmtTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  }) + " IST";
}

// ---------- sign in / out ----------
function showLogin(message = "") {
  csrf = null;
  clearInterval(statusTimer);
  statusTimer = null;
  closePanel();
  $("adminView").hidden = true;
  $("logoutBtn").hidden = true;
  $("loginView").hidden = false;
  $("loginError").textContent = message;
  $("loginUser").focus();
}

async function showAdmin(username) {
  $("loginView").hidden = true;
  $("adminView").hidden = false;
  $("logoutBtn").hidden = false;
  $("adminUser").textContent = username;
  if (!screener) {
    screener = createScreener({ mount: $("screener"), onRowClick: openPanel });
    screener.onUpdate((row) => { if (row.id === panelId) fillPanelReturns(row); });
  }
  await Promise.all([refreshStatus(), loadFunds(), loadAudit()]);
  if (!statusTimer) statusTimer = setInterval(() => refreshStatus().catch(() => {}), 15000);
}

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("loginBtn");
  btn.disabled = true;
  $("loginError").textContent = "";
  try {
    const data = await api("/api/admin/login", {
      method: "POST", json: { username: $("loginUser").value, password: $("loginPass").value },
    });
    csrf = data.csrf;
    $("loginPass").value = "";
    await showAdmin(data.username);
  } catch (err) {
    $("loginError").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$("logoutBtn").addEventListener("click", async () => {
  try { await api("/api/admin/logout", { method: "POST" }); } catch { /* already signed out */ }
  showLogin("");
});

// ---------- status ----------
async function refreshStatus() {
  const s = await api("/api/admin/status");
  const k = s.kite;
  $("kiteState").textContent = k.connected ? `Connected as ${k.kite_user_id}` : "Not connected today";
  $("kiteState").className = `big ${k.connected ? "pos" : "neg"}`;
  $("kiteDetail").textContent = k.connected
    ? `Valid until ${fmtTime(k.valid_until)} · feed: ${k.feed_message || k.feed_state}`
    : "Click Connect Zerodha, then log in with your Zerodha ID, password and TOTP.";
  const btn = $("connectBtn");
  btn.textContent = k.connected ? "Reconnect Zerodha" : "Connect Zerodha";
  btn.classList.toggle("btn-primary", !k.connected);
  $("lastTick").textContent = fmtTime(k.last_tick);
  $("viewers").textContent = String(s.viewers);
  $("fundsAsOf").textContent = s.funds_as_of || "No data uploaded";
  $("rollbackBtn").hidden = !s.has_previous_funds;
}

async function loadFunds() {
  funds = await api("/api/admin/funds");
}

async function loadAudit() {
  const rows = await api("/api/admin/audit");
  $("auditList").replaceChildren(...rows.map((r) => el("li", {},
    el("span", { class: "mono muted", text: fmtTime(new Date(r.ts * 1000).toISOString()) }), " ",
    el("strong", { text: r.event }), ` ${r.actor || ""}${r.detail ? ` · ${r.detail}` : ""}`)));
}

// ---------- Zerodha ----------
$("connectBtn").addEventListener("click", async () => {
  const btn = $("connectBtn");
  btn.disabled = true;
  try {
    const { url } = await api("/api/admin/kite/start", { method: "POST" });
    window.location.assign(url);
  } catch (e) {
    handleError(e);
    btn.disabled = false;
  }
});

$("pasteForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/admin/kite/token", { method: "POST", json: { token: $("pasteInput").value } });
    $("pasteInput").value = "";
    notice(`Zerodha connected as ${r.kite_user_id}.`);
    await Promise.all([refreshStatus(), loadAudit()]);
  } catch (err) {
    handleError(err);
  }
});

function handleKiteRedirect() {
  const params = new URLSearchParams(location.search);
  const result = params.get("kite");
  if (!result) return;
  history.replaceState(null, "", "/admin");
  if (result === "connected") notice("Zerodha connected. Live prices are streaming to all viewers.");
  else notice(KITE_MESSAGES[params.get("reason")] || "Zerodha connection failed. Please try again.", "error");
}

// ---------- AUM upload ----------
function renderPreview(title, items, isError) {
  const box = $("uploadPreview");
  box.replaceChildren(el("strong", { class: isError ? "neg" : "", text: title }),
    el("ul", {}, ...items.map((t) => el("li", { text: t }))));
  box.hidden = false;
}

$("uploadForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = $("fileInput").files[0];
  if (!file) return;
  pendingUpload = null;
  $("commitBtn").hidden = true;
  const form = new FormData();
  form.append("file", file);
  $("checkBtn").disabled = true;
  try {
    const r = await api("/api/admin/funds/preview", { method: "POST", form });
    pendingUpload = r.upload_id;
    renderPreview(`Looks good: ${r.index_count} indices, ${r.fund_count} funds, as of ${r.as_of}`,
      [...r.changes, ...r.warnings], false);
    $("commitBtn").hidden = false;
  } catch (err) {
    if (err.data && Array.isArray(err.data.errors)) renderPreview("This file can't be used:", err.data.errors, true);
    else handleError(err);
  } finally {
    $("checkBtn").disabled = false;
  }
});

$("commitBtn").addEventListener("click", async () => {
  if (!pendingUpload) return;
  try {
    const r = await api("/api/admin/funds/commit", { method: "POST", json: { upload_id: pendingUpload } });
    pendingUpload = null;
    $("commitBtn").hidden = true;
    $("uploadPreview").hidden = true;
    $("fileInput").value = "";
    notice(`Fund data updated (as of ${r.as_of}).`);
    await Promise.all([loadFunds(), refreshStatus(), loadAudit()]);
  } catch (err) {
    handleError(err);
  }
});

$("rollbackBtn").addEventListener("click", async () => {
  if (!window.confirm("Go back to the previous fund data?")) return;
  try {
    const r = await api("/api/admin/funds/rollback", { method: "POST" });
    notice(`Rolled back. Fund data is now as of ${r.as_of}.`);
    await Promise.all([loadFunds(), refreshStatus(), loadAudit()]);
  } catch (err) {
    handleError(err);
  }
});

// ---------- side panel ----------
function fundSection(title, list, emptyText) {
  const body = list.length
    ? el("ol", { class: "fund-list" }, ...list.map((f) => el("li", {}, el("span", {},
      el("span", { class: "fund-name", text: f.name }),
      el("span", { class: "fund-aum mono", text: `₹${f.aum_cr.toLocaleString("en-IN", { maximumFractionDigits: 0 })} cr` })))))
    : el("p", { class: "muted", text: emptyText });
  return el("section", { class: "fund-section" }, el("h3", { text: title }), body);
}

function fillPanelReturns(row) {
  $("panelReturns").replaceChildren(...[["1D", "day"], ["1Y", "1Y"], ["5Y", "5Y"]].map(([label, key]) => {
    const v = fmtPct(row.returns ? row.returns[key] : null);
    return el("div", { class: "stat" }, el("span", { class: "stat-label", text: label }),
      el("span", { class: `stat-value ${v.cls}`, text: v.text }));
  }));
}

function openPanel(id, trigger) {
  const row = screener && screener.getRow(id);
  if (!row) return;
  panelId = id;
  panelTrigger = trigger;
  const f = funds.indices[id] || { etfs: [], index_funds: [], proxy_note: null };
  $("panelTitle").textContent = row.name;
  $("panelCategory").textContent = row.category;
  fillPanelReturns(row);
  $("panelBody").replaceChildren(
    fundSection("Largest ETFs", f.etfs, "No ETF with AUM ≥ ₹10 cr tracks this index."),
    fundSection("Largest Index Funds", f.index_funds, "No index fund with AUM ≥ ₹10 cr tracks this index."),
    el("p", { class: "muted small", text: `AUM in ₹ crore · as of ${funds.as_of || "—"}` }),
    f.proxy_note ? el("p", { class: "muted small", text: f.proxy_note }) : null,
  );
  $("panel").hidden = false;
  $("backdrop").hidden = false;
  $("panelClose").focus();
}

function closePanel() {
  if (panelId === null) return;
  $("panel").hidden = true;
  $("backdrop").hidden = true;
  panelId = null;
  if (panelTrigger && document.contains(panelTrigger)) panelTrigger.focus();
  panelTrigger = null;
}

$("panelClose").addEventListener("click", closePanel);
$("backdrop").addEventListener("click", closePanel);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePanel(); });

// ---------- start ----------
async function init() {
  initTheme();
  handleKiteRedirect();
  try {
    const me = await api("/api/admin/me");
    csrf = me.csrf;
    await showAdmin(me.username);
  } catch (e) {
    showLogin(e instanceof ApiError && e.status === 401 ? "" : e.message);
  }
}

init();
```

- [ ] **Step 3: Run the static tests and full suite**

Run: `python3 -m pytest -q -m "not live"`
Expected: all pass, including `tests/web/test_static.py` (3 passed).

- [ ] **Step 4: Browser check (manual, local)**

```bash
DATA_DIR=./.devdata python3 -m web.manage create-admin admin     # enter a 12+ char password twice
FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000
```
Open `http://localhost:8000/admin` (Chrome treats `localhost` as secure, so the `Secure` cookie works over http).
Check, with devtools console open (expect zero errors):
1. Sign in with a wrong password → message shown; correct password → admin view.
2. Status card shows "Connected as FAKE"; viewers count ≥ 1; Fund data "As of 31 Oct 2026".
3. Click "Nifty 50" → panel with 3 ETFs (SBI ₹2,03,017 cr first) and 3 index funds; 1D value updates live.
4. While the panel is open: click a column header to sort and type in search → panel content unchanged, table re-renders behind it.
5. Esc closes; ✕ closes; backdrop click closes; focus returns to the row.
6. "Nifty Microcap 250" → "No ETF with AUM ≥ ₹10 cr tracks this index."
7. Upload `data/ETF_Index_Shortlist.xlsx` → preview → Confirm → notice; "Roll back to previous" appears and works.
8. Sign out → login view; reload `/admin` → still login view.
9. Repeat 3–5 at 390 px width: panel fills the screen.
Stop the server.

- [ ] **Step 5: Commit**

```bash
git add web/static/admin.html web/static/admin.js
git commit -m "feat(web): admin page with Zerodha connect, AUM upload and fund side panel

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Container image, Compose and Caddy

**Files:**
- Create: `.dockerignore`, `deploy/docker-compose.yml`, `deploy/Caddyfile`, `deploy/deploy.sh`, `deploy/env.example`
- Rewrite: `Dockerfile`

**Interfaces:**
- Consumes: `web.server:app`, `/healthz`, env vars from `Settings`.
- Produces: image listening on 8000 as UID 10001 with `HEALTHCHECK`; server layout `/opt/indices/{docker-compose.yml,Caddyfile,deploy.sh,.env,data/}`; `deploy.sh <image> <registry>` contract used by Task 11.

- [ ] **Step 1: Write `.dockerignore`**

```
.git
.github
.claude
**/__pycache__
**/*.pyc
.pytest_cache
.devdata
build
dist
docs
tests
tools
deploy
data
!data/ETF_Index_Shortlist.xlsx
*.db
screener/secrets_local.py
screener/nav_cache
screener/*.log
.token_cache.json
.venv
venv
```

- [ ] **Step 2: Rewrite `Dockerfile`**

```dockerfile
# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENV=prod \
    DATA_DIR=/data \
    SCREENER_DATA_DIR=/data \
    SEED_FUNDS_PATH=/app/data/ETF_Index_Shortlist.xlsx

WORKDIR /app
COPY requirements-web.txt .
RUN pip install -r requirements-web.txt

COPY screener ./screener
COPY web ./web
COPY data/ETF_Index_Shortlist.xlsx ./data/ETF_Index_Shortlist.xlsx

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown app:app /data
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips=*", "--ws-ping-interval", "20", "--ws-ping-timeout", "20"]
```

(`--forwarded-allow-ips=*` is safe because port 8000 is only reachable from Caddy on the Compose network.)

- [ ] **Step 3: Write `deploy/docker-compose.yml`**

```yaml
# Lives at /opt/indices/docker-compose.yml on the server. Values come from /opt/indices/.env.
services:
  app:
    image: ${APP_IMAGE:?set APP_IMAGE in .env}
    env_file: .env
    environment:
      ENV: prod
      DATA_DIR: /data
      SCREENER_DATA_DIR: /data
    volumes:
      - ./data:/data
    read_only: true
    tmpfs:
      - /tmp
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]
    expose: ["8000"]
    restart: unless-stopped
    logging:
      driver: awslogs
      options:
        awslogs-region: ${AWS_REGION:-ap-south-1}
        awslogs-group: /indices/app
        awslogs-create-group: "true"

  caddy:
    image: caddy:2.8.4
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
      - "443:443/udp"
    environment:
      SITE_HOST: ${SITE_HOST:?set SITE_HOST in .env}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config
    depends_on:
      app:
        condition: service_healthy
    logging:
      driver: awslogs
      options:
        awslogs-region: ${AWS_REGION:-ap-south-1}
        awslogs-group: /indices/caddy
        awslogs-create-group: "true"

volumes:
  caddy_data:
  caddy_config:
```

- [ ] **Step 4: Write `deploy/Caddyfile`**

```
{$SITE_HOST} {
	encode zstd gzip

	request_body {
		max_size 6MB
	}

	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options "nosniff"
		X-Frame-Options "DENY"
		Referrer-Policy "strict-origin-when-cross-origin"
		Permissions-Policy "camera=(), microphone=(), geolocation=()"
		Content-Security-Policy "default-src 'self'; connect-src 'self' wss://{$SITE_HOST}; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
		-Server
	}

	reverse_proxy app:8000
}
```

- [ ] **Step 5: Write `deploy/deploy.sh`**

```bash
#!/usr/bin/env bash
# Usage (run by SSM as root): /opt/indices/deploy.sh <full-image-uri> <ecr-registry>
# Pulls the image, restarts the app, waits for health, rolls back automatically on failure.
set -euo pipefail
IMAGE="$1"
REGISTRY="$2"
DIR=/opt/indices
REGION="${AWS_REGION:-ap-south-1}"
cd "$DIR"

aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"

PREV="$(grep '^APP_IMAGE=' .env | cut -d= -f2- || true)"
sed -i "s|^APP_IMAGE=.*|APP_IMAGE=${IMAGE}|" .env
docker compose pull app
docker compose up -d --remove-orphans

for _ in $(seq 1 30); do
  CID="$(docker compose ps -q app)"
  if [ -n "$CID" ] && [ "$(docker inspect -f '{{.State.Health.Status}}' "$CID")" = "healthy" ]; then
    echo "Deployed and healthy: ${IMAGE}"
    echo "${PREV}" > .previous_image
    docker image prune -f >/dev/null
    exit 0
  fi
  sleep 4
done

echo "App did not become healthy; rolling back to ${PREV}" >&2
docker compose logs --tail=80 app >&2 || true
if [ -n "${PREV}" ] && [[ "${PREV}" != "<"* ]]; then
  sed -i "s|^APP_IMAGE=.*|APP_IMAGE=${PREV}|" .env
  docker compose up -d
fi
exit 1
```

Run: `chmod +x deploy/deploy.sh`

- [ ] **Step 6: Write `deploy/env.example`**

```
# Copy to /opt/indices/.env on the server (chmod 600, owned by root). Never commit the real file.
APP_IMAGE=<filled in by deploy.sh>
SITE_HOST=indices.example.com
PUBLIC_ORIGIN=https://indices.example.com
AWS_REGION=ap-south-1

KITE_API_KEY=
KITE_API_SECRET=
# Zerodha client IDs allowed to connect, comma separated (e.g. AB1234)
KITE_ALLOWED_USER_IDS=
# Generate with: docker run --rm <image> python -m web.manage gen-key
TOKEN_ENC_KEY=

# Optional: SNS topic for email alerts
ALERT_SNS_TOPIC_ARN=
```

- [ ] **Step 7: Build and smoke-test the image locally**

```bash
docker build -t indices:local .
docker run --rm -d --name indices-smoke -p 8000:8000 -e ENV=dev -e FAKE_FEED=1 --read-only --tmpfs /tmp \
  -v "$PWD/.devdata-docker:/data" indices:local
sleep 8
curl -fsS localhost:8000/healthz
docker inspect -f '{{.State.Health.Status}}' indices-smoke
docker stop indices-smoke
```
Expected: `{"ok":true}` and `healthy` (health may read `starting` for the first ~20 s; re-run inspect). If `/data` is not writable on macOS, run `mkdir -p .devdata-docker && chmod 777 .devdata-docker` first. Add `.devdata-docker/` to `.gitignore`.

Also check prod settings fail fast: `docker run --rm indices:local` → exits with `SettingsError: Missing required settings: ...`.

- [ ] **Step 8: Commit**

```bash
echo ".devdata-docker/" >> .gitignore
git add .dockerignore Dockerfile deploy/ .gitignore
git commit -m "chore(deploy): hardened image, compose with Caddy TLS, deploy script with rollback

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 11: CI/CD workflow and AWS runbook

**Files:**
- Create: `.github/workflows/ci-deploy.yml`, `deploy/RUNBOOK.md`

**Interfaces:**
- Consumes: `requirements-dev.txt`, `Dockerfile`, `deploy/deploy.sh <image> <registry>`.
- Produces: GitHub repo variables contract: `AWS_DEPLOY_ROLE_ARN`, `ECR_REPOSITORY`, `EC2_INSTANCE_ID`, `PUBLIC_URL`. Deploy job is skipped until `AWS_DEPLOY_ROLE_ARN` is set.

- [ ] **Step 1: Write `.github/workflows/ci-deploy.yml`**

```yaml
name: ci-deploy

on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read
  id-token: write

concurrency:
  group: deploy-${{ github.ref }}
  cancel-in-progress: false

jobs:
  test:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - run: pip install -r requirements-dev.txt
      - run: >
          python -m pytest -q -m "not live"
          --ignore=tests/screener/test_app_smoke.py
          --ignore=tests/screener/test_table_model.py

  deploy:
    needs: test
    if: github.event_name == 'push' && vars.AWS_DEPLOY_ROLE_ARN != ''
    runs-on: ubuntu-24.04
    env:
      AWS_REGION: ap-south-1
    steps:
      - uses: actions/checkout@v4
      - uses: aws-actions/configure-aws-credentials@v4
        with:
          role-to-assume: ${{ vars.AWS_DEPLOY_ROLE_ARN }}
          aws-region: ${{ env.AWS_REGION }}
      - id: ecr
        uses: aws-actions/amazon-ecr-login@v2
      - uses: docker/setup-qemu-action@v3
      - uses: docker/setup-buildx-action@v3
      - uses: docker/build-push-action@v6
        with:
          context: .
          platforms: linux/arm64
          push: true
          tags: ${{ steps.ecr.outputs.registry }}/${{ vars.ECR_REPOSITORY }}:${{ github.sha }}
          cache-from: type=gha
          cache-to: type=gha,mode=max
      - name: Deploy on EC2 via SSM
        env:
          IMAGE: ${{ steps.ecr.outputs.registry }}/${{ vars.ECR_REPOSITORY }}:${{ github.sha }}
          REGISTRY: ${{ steps.ecr.outputs.registry }}
          INSTANCE: ${{ vars.EC2_INSTANCE_ID }}
        run: |
          CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
            --comment "deploy ${GITHUB_SHA::7}" \
            --parameters "commands=[\"/opt/indices/deploy.sh $IMAGE $REGISTRY\"]" \
            --query Command.CommandId --output text)
          for i in $(seq 1 60); do
            STATUS=$(aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE" \
              --query Status --output text 2>/dev/null || echo Pending)
            case "$STATUS" in Pending|InProgress|Delayed) sleep 10 ;; *) break ;; esac
          done
          aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE" \
            --query '[StandardOutputContent,StandardErrorContent]' --output text
          test "$STATUS" = "Success"
      - name: Check public health
        run: |
          for i in $(seq 1 20); do
            curl -fsS "${{ vars.PUBLIC_URL }}/healthz" && exit 0
            sleep 6
          done
          exit 1
```

- [ ] **Step 2: Write `deploy/RUNBOOK.md`**

````markdown
# Runbook — NSE Index Screener on AWS

Region: **ap-south-1 (Mumbai)**. Replace `indices.example.com` with your subdomain everywhere.

## 0. Find where your domain's DNS lives (2 minutes)
```bash
dig NS example.com +short
```
- `ns-xxx.awsdns-xx.*` → Route 53 (add the record in the Route 53 console).
- `*.ns.cloudflare.com` → Cloudflare (add the record there; set proxy to **DNS only / grey cloud**).
- `*.domaincontrol.com` → GoDaddy; anything else → your registrar's DNS page.

## 1. One-time AWS setup
1. **ECR repository:** ECR → Create repository → name `nse-indices` → private, scan on push ON.
2. **SNS topic (alerts):** SNS → Topics → Create → Standard → `indices-alerts` → Create subscription → Email → your admin email → confirm the email.
3. **Instance role:** IAM → Roles → Create → AWS service → EC2 → attach
   `AmazonSSMManagedInstanceCore`, `AmazonEC2ContainerRegistryReadOnly`, `CloudWatchAgentServerPolicy`,
   plus an inline policy:
   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "sns:Publish", "Resource": "<indices-alerts topic ARN>"},
     {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
      "Resource": "arn:aws:logs:ap-south-1:*:log-group:/indices/*"}]}
   ```
   Name it `indices-ec2`.
4. **Security group** `indices-web`: inbound TCP 80 and 443 from `0.0.0.0/0` and `::/0`, UDP 443 from same. **No port 22.**
5. **EC2 instance:** Launch → Ubuntu Server 24.04 LTS **arm64** → `t4g.small` → no key pair → security group `indices-web` →
   storage 20 GiB gp3 **encrypted** → Advanced: IAM instance profile `indices-ec2`, Metadata version **V2 only** →
   User data:
   ```bash
   #!/bin/bash
   set -eux
   apt-get update
   apt-get install -y ca-certificates curl unzip unattended-upgrades
   install -m 0755 -d /etc/apt/keyrings
   curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
   echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
   apt-get update
   apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
   curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip" -o /tmp/awscli.zip
   unzip -q /tmp/awscli.zip -d /tmp && /tmp/aws/install
   dpkg-reconfigure -f noninteractive unattended-upgrades
   mkdir -p /opt/indices/data && chown 10001:10001 /opt/indices/data
   ```
   Tag it `Name=indices-web`.
6. **Elastic IP:** EC2 → Elastic IPs → Allocate → Associate with `indices-web`.
7. **Backups:** EC2 → Lifecycle Manager → Create EBS snapshot policy → target tag `Name=indices-web` volumes →
   every 24 h at 21:30 UTC (03:00 IST) → retain 7.
8. **Alarms (CloudWatch → Alarms → Create):** `CPUUtilization > 80` for 10 min; `StatusCheckFailed >= 1` for 2 min
   (action: also "Recover this instance"); both notify `indices-alerts`.
   Disk: open a Session Manager shell, download
   `https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/arm64/latest/amazon-cloudwatch-agent.deb`, install it with
   `sudo dpkg -i amazon-cloudwatch-agent.deb`, and start it with this config at `/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json`:
   ```json
   {"metrics": {"append_dimensions": {"InstanceId": "${aws:InstanceId}"},
     "metrics_collected": {"disk": {"measurement": ["used_percent"], "resources": ["/"]}, "mem": {"measurement": ["mem_used_percent"]}}}}
   ```
   `sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json`
   then alarm `CWAgent disk_used_percent > 80` → `indices-alerts`.
9. **DNS:** add an **A record** `indices` → the Elastic IP (TTL 300) at the provider found in step 0.

## 2. GitHub → AWS deploy access (OIDC, no stored keys)
1. IAM → Identity providers → Add → OpenID Connect → URL `https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`.
2. IAM → Roles → Create → Web identity → that provider → audience `sts.amazonaws.com` → trust policy condition:
   ```json
   "StringLike": {"token.actions.githubusercontent.com:sub": "repo:AjinkyaWagh9/NSE_INDEX_SCREENER:ref:refs/heads/main"}
   ```
   Permissions (inline):
   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
     {"Effect": "Allow", "Action": ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
       "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
      "Resource": "arn:aws:ecr:ap-south-1:<account-id>:repository/nse-indices"},
     {"Effect": "Allow", "Action": "ssm:SendCommand", "Resource": [
       "arn:aws:ec2:ap-south-1:<account-id>:instance/<instance-id>",
       "arn:aws:ssm:ap-south-1::document/AWS-RunShellScript"]},
     {"Effect": "Allow", "Action": "ssm:GetCommandInvocation", "Resource": "*"}]}
   ```
   Name it `indices-github-deploy`.
3. GitHub repo → Settings → Secrets and variables → Actions → **Variables**:
   `AWS_DEPLOY_ROLE_ARN` = role ARN, `ECR_REPOSITORY` = `nse-indices`, `EC2_INSTANCE_ID` = `i-…`,
   `PUBLIC_URL` = `https://indices.example.com`.

## 3. First deploy
1. Connect: EC2 → instance → Connect → **Session Manager**. Then `sudo -i`.
2. Copy `deploy/docker-compose.yml`, `deploy/Caddyfile`, `deploy/deploy.sh` into `/opt/indices/`
   (paste with `cat > file <<'EOF' … EOF`), `chmod +x /opt/indices/deploy.sh`.
3. Create `/opt/indices/.env` from `deploy/env.example`; `chmod 600 /opt/indices/.env`.
   For `TOKEN_ENC_KEY`, after the first image exists: `docker run --rm <image> python -m web.manage gen-key`.
4. Kite developer console → your app → **Redirect URL** = `https://indices.example.com/admin/kite/callback`.
5. Push to `main` (or re-run the workflow). The deploy job builds, pushes and runs `deploy.sh`.
6. Create the admin: `cd /opt/indices && docker compose exec app python -m web.manage create-admin <name>`.
7. Open `https://indices.example.com/admin`, sign in, click **Connect Zerodha**.

## 4. Daily routine (admin)
Open `/admin` → sign in → **Connect Zerodha** → Zerodha ID, password, TOTP → back on `/admin` showing "Connected".
If not connected by 09:20 IST on a weekday, an alert email is sent.

## 5. Operations
- **Logs:** CloudWatch → Log groups → `/indices/app`, `/indices/caddy`.
- **Restart:** `cd /opt/indices && docker compose restart app` (live feed reconnects from the stored token).
- **Roll back app version:** `/opt/indices/deploy.sh "$(cat /opt/indices/.previous_image)" <registry>`.
- **Reset an admin password:** `docker compose exec app python -m web.manage reset-password <name>`.
- **Restore data:** stop the stack, create a volume from the latest DLM snapshot, swap it in, start the stack.
- **Rotate TOKEN_ENC_KEY:** change it in `.env`, `docker compose up -d`; the stored token can't be decrypted, so the admin logs in to Zerodha once.
- **Load test before go-live:** see `tools/ws_load.py`.

## 6. Cut-over from Render
After AWS is live and verified: delete the Render service, then remove `render.yaml` and `Procfile` from the repo.
````

- [ ] **Step 3: Validate the workflow syntax**

Run: `python3 -c "import yaml,sys; yaml.safe_load(open('.github/workflows/ci-deploy.yml')); print('ok')"`
Expected: `ok` (install `pyyaml` if missing: `python3 -m pip install pyyaml`).

Run the CI test command locally: `python3 -m pytest -q -m "not live" --ignore=tests/screener/test_app_smoke.py --ignore=tests/screener/test_table_model.py`
Expected: all pass.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci-deploy.yml deploy/RUNBOOK.md
git commit -m "ci: test, build arm64 image to ECR and deploy via SSM; add AWS runbook

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 12: Load test tool and browser smoke test

**Files:**
- Create: `tools/ws_load.py`, `tests/e2e/__init__.py`, `tests/e2e/test_smoke.py`
- Modify: `pytest.ini`

**Interfaces:**
- Consumes: running app with `FAKE_FEED=1`; quotes messages with `ts` (Task 4); `python -m web.manage create-admin` (Task 2); admin page DOM ids (Task 9).
- Produces: `tools/ws_load.py` CLI; opt-in e2e test (`RUN_E2E=1`).

- [ ] **Step 1: Write `tools/ws_load.py`**

```python
"""Open many viewer WebSockets against a running app and report update delay.

    ulimit -n 4096
    FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000   # other shell
    python3 tools/ws_load.py --url ws://localhost:8000/ws --clients 1000 --seconds 60

Pass criteria (spec): p95 delay < 1.0 s, no clients dropped. Watch CPU/RSS with `top` or `docker stats`.
"""
import argparse
import asyncio
import json
import statistics
import time

import websockets


async def viewer(url: str, stats: dict, stop: asyncio.Event) -> None:
    try:
        async with websockets.connect(url, open_timeout=30, max_size=2 ** 22) as ws:
            stats["connected"] += 1
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1)
                except asyncio.TimeoutError:
                    continue
                msg = json.loads(raw)
                if msg.get("type") == "quotes" and "ts" in msg:
                    stats["delays"].append(time.time() - msg["ts"])
    except websockets.ConnectionClosed as e:
        stats["closed"] += 1
        if e.rcvd and e.rcvd.code == 1013:
            stats["dropped_slow"] += 1
    except Exception:  # noqa: BLE001
        stats["failed"] += 1


async def main(url: str, clients: int, seconds: float, ramp: float) -> int:
    stats = {"connected": 0, "closed": 0, "dropped_slow": 0, "failed": 0, "delays": []}
    stop = asyncio.Event()
    tasks = []
    for _ in range(clients):
        tasks.append(asyncio.create_task(viewer(url, stats, stop)))
        await asyncio.sleep(ramp / clients)
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    d = sorted(stats["delays"])
    p50 = statistics.median(d) if d else float("nan")
    p95 = d[int(len(d) * 0.95) - 1] if d else float("nan")
    print(f"clients={clients} connected={stats['connected']} failed={stats['failed']} "
          f"closed={stats['closed']} dropped_slow={stats['dropped_slow']}")
    print(f"messages={len(d)} delay p50={p50:.3f}s p95={p95:.3f}s max={(d[-1] if d else float('nan')):.3f}s")
    ok = stats["connected"] == clients and stats["dropped_slow"] == 0 and d and p95 < 1.0
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8000/ws")
    ap.add_argument("--clients", type=int, default=1000)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--ramp", type=float, default=20, help="seconds to open all clients")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.url, a.clients, a.seconds, a.ramp)))
```

- [ ] **Step 2: Run the load test locally**

```bash
ulimit -n 4096
FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000 &
sleep 5
python3 tools/ws_load.py --clients 1000 --seconds 60
kill %1
```
Expected: `PASS`, `connected=1000`, `p95 < 1.0s`. Record the output (and `top` CPU/RSS for the uvicorn process) in the commit message body. If it fails, stop and report — do not tune blindly.

- [ ] **Step 3: Register the e2e marker**

`pytest.ini` (replace whole file):
```ini
[pytest]
markers =
    live: tests that hit real network endpoints
    e2e: browser tests (need RUN_E2E=1 and `pip install pytest-playwright && playwright install chromium`)
```

- [ ] **Step 4: Write `tests/e2e/test_smoke.py`**

`tests/e2e/__init__.py`: empty file.

```python
"""Browser smoke test. Opt-in: RUN_E2E=1 python3 -m pytest tests/e2e -q"""
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytestmark = [pytest.mark.e2e,
              pytest.mark.skipif(os.environ.get("RUN_E2E") != "1", reason="set RUN_E2E=1 to run")]
playwright = pytest.importorskip("playwright.sync_api")

PW = "e2e test password 123"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    env = {**os.environ, "ENV": "dev", "FAKE_FEED": "1", "DATA_DIR": str(data)}
    subprocess.run([sys.executable, "-c",
                    "from web.manage import main; import sys; "
                    f"sys.exit(main(['create-admin','e2e'], prompt=lambda: {PW!r}))"], env=env, check=True)
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "web.server:app", "--port", str(port)], env=env)
    base = f"http://localhost:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(params=[(1280, 900), (390, 844)], ids=["desktop", "phone"])
def page(request):
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width": request.param[0], "height": request.param[1]})
        errors = []
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(str(e)))
        yield pg
        browser.close()
        assert errors == []


def test_public_page(server, page):
    page.goto(server + "/")
    page.wait_for_selector("tbody tr")
    assert page.locator("tbody tr").count() > 50
    page.click("th:has-text('Index')")
    page.fill("input[type=search]", "bank")
    assert page.locator("tbody tr").count() >= 3
    assert page.locator("text=Largest ETFs").count() == 0


def test_admin_panel(server, page):
    page.goto(server + "/admin")
    page.fill("#loginUser", "e2e")
    page.fill("#loginPass", PW)
    page.click("#loginBtn")
    page.wait_for_selector("#adminView:not([hidden])")
    page.wait_for_selector("tbody tr[data-id='NIFTY 50']")
    page.click("tbody tr[data-id='NIFTY 50']")
    panel = page.locator("#panel")
    panel.wait_for(state="visible")
    assert "SBI Nifty 50 ETF" in panel.inner_text()
    page.click("th:has-text('5Y')")              # re-sort behind the open panel
    page.fill("input[type=search]", "midcap")
    assert "SBI Nifty 50 ETF" in panel.inner_text()
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden")
```

- [ ] **Step 5: Run the e2e test**

```bash
python3 -m pip install pytest-playwright && python3 -m playwright install chromium
RUN_E2E=1 python3 -m pytest tests/e2e -q
```
Expected: `4 passed` (2 tests × 2 viewports). Then confirm the default run skips them: `python3 -m pytest -q -m "not live"` → e2e tests reported as skipped, everything else passes.

- [ ] **Step 6: Commit**

```bash
git add tools/ws_load.py tests/e2e/ pytest.ini
git commit -m "test: WebSocket load test tool and opt-in Playwright smoke test

<paste load-test PASS output here>

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Self-review notes (plan vs spec)

- Spec deviations, all simplifications, recorded in the spec in the same commit as this plan:
  1. No Tailwind build; one hand-written `app.css` (fewer moving parts; CSP-clean).
  2. `SESSION_SECRET` dropped — session IDs are random server-side rows; nothing is signed.
  3. Login rate limit implemented in-app (`LoginRateLimiter`), because stock Caddy has no rate limiter.
  4. Quotes messages carry `ts` (epoch) so the load test can measure delay.
- Every spec section maps to a task: settings/secrets (1), auth/CSRF/lockout/audit (2, 7), funds parsing/upload/rollback/seed (3, 7, 9), broadcaster/slow clients/public rows (4), Kite state/allowlist/encryption/restore/06:00 expiry (5), jobs/alerts (6), hardening: CORS removed, WS origin, docs off, noindex, generic 500 (7), front-end + side panel (8, 9), container/Caddy/CSP/compose (10), CI/CD + AWS + DNS + runbook (11), load + browser tests (12).
````

