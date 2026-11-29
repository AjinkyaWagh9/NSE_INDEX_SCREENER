import asyncio
import threading
import time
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
    store = BarStore(tmp_path / "bars.db")
    service = ScreenerService(universe, store)
    bc = Broadcaster(make_row_builder(service), now_str=lambda: "10:00:00")
    bc.start(None)
    fk = FakeKite()
    fk.sessions["rt1"] = ("acc1", "AB1234")
    fk.valid["acc1"] = "AB1234"
    ist = IstClock(datetime(2026, 11, 30, 10, 0, tzinfo=IST))
    fernet = Fernet(Fernet.generate_key())

    def manager(**overrides):
        kw = dict(kite_factory=fk.kite_factory, client_factory=fk.client_factory,
                  feed_factory=fk.feed_factory, clock=ist, run_in_thread=lambda fn: fn())
        kw.update(overrides)
        return KiteSessionManager(settings, db, service, bc, fernet, **kw)
    yield SimpleNamespace(mgr=manager(), manager=manager, fk=fk, ist=ist, db=db, fernet=fernet, bc=bc,
                          service=service)
    store.close()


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


def test_state_valid_at_exactly_ttl(env):
    url = env.mgr.start_login(1)
    env.db.clock.advance(600)
    assert env.mgr.complete_login(1, "rt1", state_of(url)) == "AB1234"


def test_wrong_admin_burns_state(env):
    url = env.mgr.start_login(1)
    with pytest.raises(KiteLoginError):
        env.mgr.complete_login(2, "rt1", state_of(url))
    assert env.db.query_one("SELECT 1 FROM kite_state WHERE state=?", (state_of(url),)) is None


def test_state_consumed_once_under_concurrency(env):
    state = state_of(env.mgr.start_login(1))
    mgr = env.manager(run_in_thread=lambda fn: None)
    n = 10
    barrier = threading.Barrier(n)
    results, errors = [], []

    def worker():
        barrier.wait()
        try:
            results.append(mgr.complete_login(1, "rt1", state))
        except KiteLoginError as e:
            errors.append(e.code)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["AB1234"] and errors == ["bad_state"] * (n - 1)


def _slow_factory(fk):
    def factory(*args, **kwargs):
        time.sleep(0.002)  # widen the window between "old feed dropped" and "new feed assigned"
        return fk.feed_factory(*args, **kwargs)
    return factory


def _live_feeds(fk):
    return [f for f in fk.feeds if not f.stopped]


def test_concurrent_launches_leave_one_owned_feed(env):
    mgr = env.manager(feed_factory=_slow_factory(env.fk), run_in_thread=lambda fn: None)
    for _ in range(20):
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait()
            mgr.connect_pasted("acc1")

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        live = _live_feeds(env.fk)
        assert len(live) == 1 and live[0] is mgr._feed


def test_clear_racing_launch(env):
    mgr = env.manager(feed_factory=_slow_factory(env.fk), run_in_thread=lambda fn: None)
    for _ in range(20):
        barrier = threading.Barrier(2)

        def connect():
            barrier.wait()
            mgr.connect_pasted("acc1")

        def clear():
            barrier.wait()
            time.sleep(0.001)
            mgr.clear("cleared")

        threads = [threading.Thread(target=connect), threading.Thread(target=clear)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        live = _live_feeds(env.fk)
        if mgr.connected:
            assert len(live) == 1 and live[0] is mgr._feed
        else:
            assert live == [] and mgr._feed is None


def test_restore_rechecks_allowed_user(env, tmp_path):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    env.mgr.stop()
    other = Settings.from_env({"KITE_API_KEY": "key", "KITE_API_SECRET": "secret",
                               "KITE_ALLOWED_USER_IDS": "ZZ9999", "DATA_DIR": str(tmp_path)})
    fresh = KiteSessionManager(other, env.db, env.service, env.bc, env.fernet,
                               kite_factory=env.fk.kite_factory, client_factory=env.fk.client_factory,
                               feed_factory=env.fk.feed_factory, clock=env.ist,
                               run_in_thread=lambda fn: fn())
    n_feeds = len(env.fk.feeds)
    assert fresh.restore() is False and not fresh.connected
    assert len(env.fk.feeds) == n_feeds
    assert env.db.query_one("SELECT 1 FROM kite_token") is None
    audit = env.db.recent_audit(1)[0]
    assert audit["event"] == "kite_token_expired" and audit["detail"] == "user_not_allowed"


def test_exchange_missing_access_token(env):
    class NoTokenKite:
        def __init__(self, api_key):
            pass

        def generate_session(self, request_token, api_secret):
            return {"user_id": "AB1234"}

    mgr = env.manager(kite_factory=NoTokenKite)
    with pytest.raises(KiteLoginError) as e:
        mgr.connect_pasted("https://x/cb?request_token=rt1&status=success")
    assert e.value.code == "exchange_failed" and not mgr.connected


def test_validate_network_error_is_exchange_failed(env):
    class DownClient:
        def __init__(self, api_key, token):
            self.kite = self

        def profile(self):
            return {"user_id": "AB1234"}

        def validate(self):
            raise ConnectionError("network down acc1")

    mgr = env.manager(client_factory=DownClient)
    with pytest.raises(KiteLoginError) as e:
        mgr.connect_pasted("acc1")
    assert e.value.code == "exchange_failed" and "acc1" not in str(e.value)
    assert not mgr.connected and env.db.query_one("SELECT 1 FROM kite_token") is None


def test_feed_start_failure_clears(env):
    started = []

    class BrokenFeed:
        def __init__(self, *args, **kwargs):
            self.stopped = False
            started.append(self)

        def start(self):
            raise RuntimeError("ticker exploded")

        def stop(self):
            self.stopped = True

    mgr = env.manager(feed_factory=BrokenFeed)
    with pytest.raises(KiteLoginError) as e:
        mgr.connect_pasted("acc1")
    assert e.value.code == "exchange_failed" and "live feed" in str(e.value)
    assert not mgr.connected and mgr._feed is None and all(f.stopped for f in started)
    assert env.db.query_one("SELECT 1 FROM kite_token") is None
    assert env.db.recent_audit(1)[0]["detail"] == "launch_failed"


def test_restore_expired_row_is_audited(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    env.mgr.stop()
    env.ist.dt = datetime(2026, 12, 1, 7, 0, tzinfo=IST)
    fresh = env.manager()
    assert fresh.restore() is False
    audit = env.db.recent_audit(1)[0]
    assert audit["event"] == "kite_token_expired" and audit["detail"] == "expired"


def test_quotes_delivered_via_running_loop(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    feed = env.fk.feeds[-1]
    env.bc.flush()
    env.mgr.last_tick = None
    token = env.service.kite_tokens()[0]

    async def main():
        env.mgr.attach_loop(asyncio.get_running_loop())
        t = threading.Thread(target=feed.on_quotes,
                             args=([Quote(token, 102.0, 100.0, 100.0, datetime(2026, 11, 30, 10, 1))],))
        t.start()
        t.join()
        assert env.mgr.last_tick is None  # scheduled on the loop, not run on the feed thread
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(main())
    assert env.mgr.last_tick is not None
    assert env.bc.flush() is True


def test_stale_feed_is_stopped_again_when_it_connects_late(env):
    feeds = []

    class LateFeed:
        """Like KiteTicker before its handshake: the first stop() does nothing."""

        def __init__(self, api_key, token, tokens, on_quotes, on_status):
            self.on_quotes, self.on_status = on_quotes, on_status
            self.stop_calls = 0
            self.stopped = False
            feeds.append(self)

        def start(self):
            pass

        def stop(self):
            self.stop_calls += 1
            if self.stop_calls > 1:
                self.stopped = True

    mgr = env.manager(feed_factory=LateFeed, run_in_thread=lambda fn: None)
    mgr.connect_pasted("acc1")
    stale = feeds[0]
    mgr.connect_pasted("acc1")
    current = feeds[1]
    assert stale.stop_calls == 1 and not stale.stopped
    stale.on_status("live", "")
    assert stale.stop_calls == 2 and stale.stopped
    token = env.service.kite_tokens()[0]
    stale.on_quotes([Quote(token, 101.0, 100.0, 100.0, datetime(2026, 11, 30, 10, 0))])
    assert stale.stop_calls == 3
    assert mgr.connected and mgr._feed is current and current.stop_calls == 0
    assert mgr.last_tick is None  # stale ticks are not applied


def test_restore_failure_does_not_wipe_newer_session(env):
    env.mgr.complete_login(1, "rt1", state_of(env.mgr.start_login(1)))
    env.mgr.stop()
    env.fk.valid["acc2"] = "AB1234"
    holder = {}

    class RacingClient:
        """validate() of the stored token: a fresh login lands, then Zerodha rejects the old token."""

        def __init__(self, api_key, token):
            self.kite = self

        def validate(self):
            holder["mgr"].connect_pasted("acc2")
            from screener.core.kite_client import TokenError
            raise TokenError("Token invalid or expired")

    def client_factory(api_key, token):
        if token == "acc1":
            return RacingClient(api_key, token)
        return env.fk.client_factory(api_key, token)

    fresh = env.manager(client_factory=client_factory, run_in_thread=lambda fn: None)
    holder["mgr"] = fresh
    assert fresh.restore() is False
    assert fresh.connected and fresh.kite_user_id == "AB1234"
    row = env.db.query_one("SELECT enc_token FROM kite_token WHERE id=1")
    assert row is not None and env.fernet.decrypt(row["enc_token"]) == b"acc2"
    assert not env.fk.feeds[-1].stopped and fresh._feed is env.fk.feeds[-1]

