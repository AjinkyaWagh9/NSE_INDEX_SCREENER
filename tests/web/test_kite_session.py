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
