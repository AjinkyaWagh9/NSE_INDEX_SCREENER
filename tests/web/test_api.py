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


def build(tmp_path, extra=None, valuation_fetch=None):
    fk = FakeKite()
    fk.sessions["rt1"] = ("acc1", "AB1234")
    fk.valid["acc1"] = "AB1234"
    env = {"KITE_API_KEY": "key", "KITE_API_SECRET": "secret", "KITE_ALLOWED_USER_IDS": "AB1234",
           "DATA_DIR": str(tmp_path), "SEED_FUNDS_PATH": str(SHEET), **(extra or {})}
    app = create_app(Settings.from_env(env),
                     kite_kwargs=dict(kite_factory=fk.kite_factory, client_factory=fk.client_factory,
                                      feed_factory=fk.feed_factory, run_in_thread=lambda fn: fn()),
                     start_background=False, valuation_fetch=valuation_fetch)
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
    tri = env.client.get("/api/tri").json()
    assert tri["as_of"] == "30 Nov 2026"
    assert tri["periods"] == ["1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y"]
    assert len(tri["rows"]) == 130
    assert all("etfs" not in r and "index_funds" not in r for r in tri["rows"])
    n50 = next(r for r in tri["rows"] if r["id"] == "NIFTY 50")
    assert n50["returns"]["1M"] == pytest.approx(0.1348)
    assert n50["returns"]["5Y"] == pytest.approx(0.1029)
    st = env.client.get("/api/status").json()
    assert st["type"] == "status" and st["state"] == "offline"


def test_index_page(env):
    r = env.client.get("/")
    assert r.status_code == 200 and "NSE Index Screener" in r.text


def test_history_endpoint(env):
    from datetime import date
    from screener.core.returns import Bar
    env.ctx.service.store.upsert_bars("NIFTY 50", [Bar(date(2026, 11, 19), 99.0, 100.0)], "kite")
    env.ctx.service._bars.pop("NIFTY 50", None)
    r = env.client.get("/api/history", params={"id": "NIFTY 50"})
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "NIFTY 50" and body["bars"] == [["2026-11-19", 99.0, 100.0]]
    assert "etfs" not in body and "index_funds" not in body
    assert env.client.get("/api/history", params={"id": "UNKNOWN"}).status_code == 404


def test_static_no_cache(env):
    r = env.client.get("/static/admin.html")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and "etag" in r.headers


def test_websocket_sends_status(env):
    with env.client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "status"
        assert env.ctx.broadcaster.client_count == 1


def test_websocket_rejected_when_at_client_cap(env, monkeypatch):
    monkeypatch.setattr("web.routes_public.MAX_WS_CLIENTS", 1)
    with env.client.websocket_connect("/ws") as first:
        assert first.receive_json()["type"] == "status"
        with pytest.raises(WebSocketDisconnect) as exc:
            with env.client.websocket_connect("/ws") as second:
                second.receive_json()
        assert exc.value.code == 1013
        assert env.ctx.broadcaster.client_count == 1


# ---------- auth ----------
ADMIN_ENDPOINTS = [
    ("get", "/api/admin/me"), ("get", "/api/admin/status"), ("get", "/api/admin/funds"),
    ("get", "/api/admin/audit"), ("post", "/api/admin/logout"), ("post", "/api/admin/kite/start"),
    ("post", "/api/admin/kite/token"), ("post", "/api/admin/funds/preview"),
    ("post", "/api/admin/funds/commit"), ("post", "/api/admin/funds/rollback"),
    ("post", "/api/admin/valuation/upload"), ("post", "/api/admin/valuation/fetch"),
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
    assert f["as_of"] == "30 Nov 2026" and len(f["indices"]) == 130
    assert f["indices"]["NIFTY 50"]["etfs"][0] == {"rank": 1, "name": "SBI Nifty 50 ETF", "aum_cr": 203017.0}
    assert f["indices"]["NIFTY 50"]["tri_returns"]["1M"] == pytest.approx(0.1348)


def test_upload_preview_commit_rollback(env):
    csrf = login(env)
    h = {"X-CSRF-Token": csrf}
    files = {"file": ("s.xlsx", SHEET.read_bytes(),
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    p = env.client.post("/api/admin/funds/preview", files=files, headers=h).json()
    assert p["ok"] and p["index_count"] == 130 and p["fund_count"] == 315 and p["as_of"] == "30 Nov 2026"
    r = env.client.post("/api/admin/funds/commit", json={"upload_id": p["upload_id"]}, headers=h)
    assert r.json() == {"ok": True, "as_of": "30 Nov 2026"}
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


# ---------- upload guard / cookie flags ----------
def test_login_cookie_flags(env):
    env.ctx.auth.create_admin("admin", PW)
    r = env.client.post("/api/admin/login", json={"username": "admin", "password": PW})
    c = r.headers["set-cookie"]
    low = c.lower()
    assert "__Host-sid=" in c and "httponly" in low and "secure" in low
    assert "samesite=lax" in low and "path=/" in low and "domain=" not in low


def test_upload_anonymous_big_body_401(env):
    big = b"x" * (7 * 1024 * 1024)
    r = env.client.post("/api/admin/funds/preview", files={"file": ("a.xlsx", big)})
    assert r.status_code == 401 and r.json() == {"detail": "Please sign in"}


def test_upload_signed_in_big_body_413(env):
    h = {"X-CSRF-Token": login(env)}
    big = b"x" * (7 * 1024 * 1024)
    r = env.client.post("/api/admin/funds/preview", files={"file": ("a.xlsx", big)}, headers=h)
    assert r.status_code == 413


def test_upload_guard_counts_chunked_bodies(env):
    import asyncio
    from web.upload_guard import UploadGuard, UPLOAD_BODY_LIMIT
    env.ctx.auth.create_admin("guard", PW)
    sid = env.ctx.auth.login("guard", PW, "1.1.1.1").id
    seen = []

    async def downstream(scope, receive, send):
        while True:
            m = await receive()
            if m["type"] != "http.request":
                break
            seen.append(len(m["body"]))
            if not m.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    chunks = iter([{"type": "http.request", "body": b"x" * (1024 * 1024), "more_body": True}] * 20)

    async def receive():
        return next(chunks, {"type": "http.disconnect"})

    out = []

    async def send(m):
        out.append(m)

    scope = {"type": "http", "method": "POST", "path": "/api/admin/funds/preview",
             "headers": [(b"cookie", f"__Host-sid={sid}".encode())],
             "app": SimpleNamespace(state=SimpleNamespace(ctx=env.ctx))}
    asyncio.run(UploadGuard(downstream)(scope, receive, send))
    assert out[0]["status"] == 413
    assert sum(seen) <= UPLOAD_BODY_LIMIT


# ---------- admin bootstrap (Render free plan has no shell) ----------
BOOT = {"ADMIN_BOOTSTRAP_USERNAME": "boss", "ADMIN_BOOTSTRAP_PASSWORD": "bootstrap password 1"}


def test_admin_bootstrap_creates_admin_on_boot(tmp_path):
    app, _ = build(tmp_path, BOOT)
    with TestClient(app, base_url="https://testserver") as client:
        r = client.post("/api/admin/login", json={"username": "boss", "password": "bootstrap password 1"})
        assert r.status_code == 200
        assert "admin_bootstrap" in [a["event"] for a in app.state.ctx.db.recent_audit(50)]


def test_admin_bootstrap_never_overwrites_existing_password(tmp_path):
    app, _ = build(tmp_path)
    with TestClient(app, base_url="https://testserver"):
        app.state.ctx.auth.create_admin("boss", "the real password 1")
    app2, _ = build(tmp_path, BOOT)
    with TestClient(app2, base_url="https://testserver") as client:
        ok = client.post("/api/admin/login", json={"username": "boss", "password": "the real password 1"})
        assert ok.status_code == 200
        bad = client.post("/api/admin/login", json={"username": "boss", "password": "bootstrap password 1"})
        assert bad.status_code == 401


def test_admin_bootstrap_never_logs_password(tmp_path, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    app, _ = build(tmp_path, BOOT)
    with TestClient(app, base_url="https://testserver"):
        pass
    assert "Created admin 'boss'" in caplog.text
    assert "bootstrap password 1" not in caplog.text


# ---------- P/E, P/B ----------
from datetime import date as _date  # noqa: E402

from tests.web.test_valuation import csv_bytes  # noqa: E402
from web.valuation import ValuationError, ValuationSnapshot  # noqa: E402


def test_valuation_public_endpoint(env):
    r = env.client.get("/api/valuation", params={"id": "NIFTY 50"})
    assert r.status_code == 200 and r.json() == {"id": "NIFTY 50", "as_of": None, "pe": None, "pb": None,
                                                 "dy": None}
    assert env.client.get("/api/valuation", params={"id": "NOPE"}).status_code == 404


def test_valuation_upload_by_admin(env):
    h = {"X-CSRF-Token": login(env)}
    r = env.client.post("/api/admin/valuation/upload", files={"file": ("ind.csv", csv_bytes(), "text/csv")},
                        headers=h)
    assert r.json() == {"ok": True, "as_of": "03 Dec 2026", "count": 2}
    v = env.client.get("/api/valuation", params={"id": "NIFTY 50"}).json()
    assert (v["pe"], v["pb"], v["dy"], v["as_of"]) == (20.89, 3.15, 1.33, "03 Dec 2026")
    assert env.client.get("/api/admin/status").json()["valuation"] == {
        "as_of": "03 Dec 2026", "source": "admin", "count": 2}
    assert "valuation_upload" in [a["event"] for a in env.client.get("/api/admin/audit").json()]
    bad = env.client.post("/api/admin/valuation/upload", files={"file": ("x.csv", b"a,b\n1,2", "text/csv")},
                          headers=h)
    assert bad.status_code == 422 and not bad.json()["ok"]


def test_valuation_upload_big_body_rejected_before_parsing(env):
    h = {"X-CSRF-Token": login(env)}
    big = b"0" * (7 * 1024 * 1024)
    r = env.client.post("/api/admin/valuation/upload", files={"file": ("a.csv", big)}, headers=h)
    assert r.status_code == 413


def test_valuation_fetch_now(tmp_path):
    calls = []

    def fetch(today):
        calls.append(today)
        if len(calls) == 1:
            return ValuationSnapshot(_date(2026, 12, 3), "nse", {"NIFTY 50": {"pe": 20.0, "pb": 3.0, "dy": 1.0}})
        raise ValuationError(["No closing file found in the last 7 days"])

    app, _ = build(tmp_path, valuation_fetch=fetch)
    with TestClient(app, base_url="https://testserver") as client:
        env = SimpleNamespace(client=client, ctx=app.state.ctx)
        h = {"X-CSRF-Token": login(env)}
        r = client.post("/api/admin/valuation/fetch", headers=h).json()
        assert r["ok"] and r["updated"] and r["as_of"] == "03 Dec 2026" and r["source"] == "nse"
        r2 = client.post("/api/admin/valuation/fetch", headers=h)
        assert r2.status_code == 502 and "No closing file" in r2.json()["detail"]
