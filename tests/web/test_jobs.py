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
        self.partial = []  # index ids refresh_amfi reports as failed (others succeeded)

    def refresh_amfi(self, fetch):
        self.amfi += 1
        if self.fail_amfi:
            raise RuntimeError("AMFI down")
        return list(self.partial)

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


def test_failed_publish_is_retried():
    sent, calls = [], []

    class Pub:
        def publish(self, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("SNS down")
            sent.append(kw)

    a = Alerts("arn:aws:sns:ap-south-1:1:t", "ap-south-1", publisher=Pub(), clock=lambda: at(9, 30))
    assert a.notify("k", "S", "B") is False
    assert a.notify("k", "S", "B") is True
    assert a.notify("k", "S", "B") is False
    assert len(sent) == 1


def test_amfi_failure_retried_every_15_minutes():
    now = Now(at(7, 0))
    svc = StubService(fail_amfi=True)
    jobs, _, _, _, _, changed = make(now, service=svc)
    run(jobs)
    assert svc.amfi == 1 and changed == []
    svc.fail_amfi = False
    now.dt = at(7, 10)
    run(jobs)
    assert svc.amfi == 1
    now.dt = at(7, 15)
    run(jobs)
    assert svc.amfi == 2 and changed == [1]
    now.dt = at(7, 59)
    run(jobs)
    assert svc.amfi == 2
    now.dt = at(8, 0)
    run(jobs)
    assert svc.amfi == 3


def test_restore_not_attempted_when_connected_or_no_token():
    jobs, kite, *_ = make(Now(at(9, 0)))
    kite.stored = False
    run(jobs)
    assert kite.restores == 0
    kite.stored, kite.connected = True, True
    run(jobs)
    assert kite.restores == 0


def test_closes_not_captured_on_saturday_or_after_1600():
    jobs, kite, svc, *_ = make(Now(at(15, 35, day=35)))
    kite.connected = True
    run(jobs)
    assert svc.closes == 0
    jobs, kite, svc, *_ = make(Now(at(16, 1)))
    kite.connected = True
    run(jobs)
    assert svc.closes == 0


def test_slow_amfi_does_not_delay_restore_and_times_out(monkeypatch):
    monkeypatch.setattr("web.jobs.JOB_TIMEOUT", 0.2)
    now = Now(at(7, 0))
    jobs, kite, svc, auth, _, _ = make(now)
    kite.stored = True
    calls = []

    async def slow_amfi_to_thread(fn, *args):
        calls.append(fn.__name__)
        if fn.__name__ == "_refresh_amfi_locked":
            await asyncio.sleep(30)  # AMFI hangs; the job timeout must cut it short
        return fn(*args)

    jobs._to_thread = slow_amfi_to_thread

    async def tick_bounded():
        await asyncio.wait_for(jobs.tick(), timeout=5)

    asyncio.run(tick_bounded())
    assert kite.restores == 1 and kite.expiries == 1
    assert calls.index("restore") < calls.index("_refresh_amfi_locked")
    assert auth.cleanups == 1  # jobs after the timed-out one still ran
    assert svc.amfi == 0 and jobs._amfi_failed  # timed out -> retried after AMFI_RETRY_EVERY


def test_amfi_skipped_while_earlier_worker_still_running():
    import web.jobs
    now = Now(at(7, 0))
    jobs, _, svc, _, _, changed = make(now)
    assert web.jobs._AMFI_LOCK.acquire(blocking=False)  # a timed-out worker is still refreshing
    try:
        run(jobs)
    finally:
        web.jobs._AMFI_LOCK.release()
    assert svc.amfi == 0 and jobs._amfi_failed and changed == []
    now.dt = at(7, 15)
    run(jobs)
    assert svc.amfi == 1 and not jobs._amfi_failed and changed == [1]


def test_amfi_partial_failure_is_retried_in_15_minutes():
    # One scheme timing out must not leave its row empty until tomorrow's 08:00 run.
    now = Now(at(7, 0))
    svc = StubService()
    svc.partial = ["NIFTY G-SEC SEP 2027"]
    jobs, _, _, _, _, changed = make(now, service=svc)
    run(jobs)
    assert svc.amfi == 1 and jobs._amfi_failed and changed == [1]  # the others did refresh
    svc.partial = []
    now.dt = at(7, 15)
    run(jobs)
    assert svc.amfi == 2 and not jobs._amfi_failed and changed == [1, 1]
    now.dt = at(7, 45)
    run(jobs)
    assert svc.amfi == 2


class StubValuation:
    def __init__(self):
        self.snap = None

    def current(self):
        return self.snap

    def save_if_newer(self, snap):
        if self.snap is not None and self.snap.as_of >= snap.as_of:
            return False
        self.snap = snap
        return True


def test_valuation_fetched_at_boot_then_after_1830_retrying_hourly():
    from datetime import date
    from web.valuation import ValuationSnapshot
    now = Now(datetime(2026, 12, 4, 9, 0))         # Friday morning
    fetched, avail = [], {"day": date(2026, 12, 3)}

    def fetch(today):
        fetched.append(now.dt)
        if avail["day"] is None:
            raise ConnectionError("NSE blocked")
        return ValuationSnapshot(avail["day"], "nse", {})

    val = StubValuation()
    jobs, *_ = make(now)
    jobs._valuation, jobs._valuation_fetch = val, fetch
    run(jobs)
    assert len(fetched) == 1 and val.snap.as_of == date(2026, 12, 3)     # boot fetch
    now.dt = datetime(2026, 12, 4, 15, 0)
    run(jobs)
    assert len(fetched) == 1                                              # up to date until 18:30
    now.dt = datetime(2026, 12, 4, 18, 40)
    avail["day"] = None
    run(jobs)
    assert len(fetched) == 2                                              # failed (blocked)
    now.dt = datetime(2026, 12, 4, 19, 10)
    run(jobs)
    assert len(fetched) == 2                                              # waits an hour
    now.dt = datetime(2026, 12, 4, 19, 41)
    avail["day"] = date(2026, 12, 4)
    run(jobs)
    assert len(fetched) == 3 and val.snap.as_of == date(2026, 12, 4)
    now.dt = datetime(2026, 12, 6, 12, 0)                                 # Sunday: Friday is latest
    run(jobs)
    assert len(fetched) == 3
