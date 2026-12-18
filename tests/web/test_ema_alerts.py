from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from screener.core.config import IST
from screener.core.kite_client import Quote
from screener.core.returns import Bar
from tests.web.conftest import SHEET
from tests.web.fakes import FakeKite
from web.app import create_app
from web.ema_alerts import EmaAlertManager
from web.settings import Settings


def _seed_weekly_bars(service, index_id: str, weekly_closes: list[float], start_monday: date):
    bars = []
    for w, close in enumerate(weekly_closes):
        fri = start_monday + timedelta(days=w * 7 + 4)
        bars.append(Bar(fri, close, close))
    service.store.upsert_bars(index_id, bars, "kite")
    service._bars.pop(index_id, None)


def _build_app(tmp_path, clock_now=None):
    fk = FakeKite()
    fk.sessions["rt1"] = ("acc1", "AB1234")
    fk.valid["acc1"] = "AB1234"
    env = {
        "KITE_API_KEY": "key",
        "KITE_API_SECRET": "secret",
        "KITE_ALLOWED_USER_IDS": "AB1234",
        "DATA_DIR": str(tmp_path),
        "SEED_FUNDS_PATH": str(SHEET),
    }
    app = create_app(
        Settings.from_env(env),
        kite_kwargs=dict(
            kite_factory=fk.kite_factory,
            client_factory=fk.client_factory,
            feed_factory=fk.feed_factory,
            run_in_thread=lambda fn: fn(),
        ),
        start_background=False,
    )
    if clock_now is not None:
        app.state.ctx.ema_alerts._clock = clock_now
    return app, fk


def test_ema_alert_manager_dedups_per_week_and_retriggers_next_week(tmp_path):
    app, _ = _build_app(tmp_path)
    ctx = app.state.ctx

    # 59 weeks at 100, week 60 at 104, week 61 at 100.2 (touch 50W EMA from above)
    start = date(2025, 1, 6)
    closes = [100.0] * 59 + [104.0, 100.2]
    _seed_weekly_bars(ctx.service, "NIFTY 50", closes, start)
    last_fri = start + timedelta(days=(len(closes) - 1) * 7 + 4)

    now = [datetime(last_fri.year, last_fri.month, last_fri.day, 15, 0, tzinfo=IST)]
    mgr = EmaAlertManager(ctx.service, ctx.db, clock=lambda: now[0])

    first = mgr.evaluate(["NIFTY 50"])
    assert len(first) == 1
    assert first[0]["index_id"] == "NIFTY 50"
    assert first[0]["ema_period"] == 50
    assert first[0]["direction"] == "from_above"
    assert first[0]["direction_label"] == "Testing from above"

    # Same week: repeated evaluations do NOT duplicate
    assert mgr.evaluate(["NIFTY 50"]) == []

    # Restarting manager (fresh _seen from SQLite) still deduplicates same week
    mgr2 = EmaAlertManager(ctx.service, ctx.db, clock=lambda: now[0])
    assert mgr2.evaluate(["NIFTY 50"]) == []

    # Next week: crossing back from below triggers a new alert for the new ISO week
    next_mon = last_fri + timedelta(days=3)
    now[0] = datetime(next_mon.year, next_mon.month, next_mon.day, 10, 0, tzinfo=IST)
    # First move below EMA in week 61, then rally back to touch from below in week 62
    _seed_weekly_bars(ctx.service, "NIFTY 50", [100.0] * 59 + [104.0, 96.0, 99.8], start)
    second = mgr2.evaluate(["NIFTY 50"])
    assert len(second) == 1
    assert second[0]["direction"] == "from_below"
    assert second[0]["week_key"] != first[0]["week_key"]
    assert len(mgr2.recent()) == 2


def test_api_alerts_and_websocket_live_ema_popup(tmp_path, monkeypatch):
    start = date(2025, 1, 6)
    # 59 weeks at 100, week 60 at 105 (well above 50W EMA)
    closes = [100.0] * 59 + [105.0]
    next_mon = start + timedelta(days=len(closes) * 7)
    now = datetime(next_mon.year, next_mon.month, next_mon.day, 11, 30, tzinfo=IST)

    monkeypatch.setattr("web.ema_alerts.now_ist", lambda: now)
    monkeypatch.setattr("web.rows.today_ist", lambda: now.date())

    app, _ = _build_app(tmp_path, clock_now=lambda: now)
    ctx = app.state.ctx
    _seed_weekly_bars(ctx.service, "NIFTY 50", closes, start)
    token = next(i.kite_instrument_token for i in ctx.universe if i.id == "NIFTY 50")

    with TestClient(app, base_url="https://testserver") as client:
        # Before live tick: no alerts yet
        res0 = client.get("/api/alerts")
        assert res0.status_code == 200
        assert res0.json()["alerts"] == []

        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "status"

            # Live tick drops NIFTY 50 down to 100.2 (touching 50W EMA from above)
            ctx.service.apply_quotes([Quote(token, 100.2, 104.0, 105.0, now)])
            ctx.broadcaster.mark_changed(["NIFTY 50"])
            assert ctx.broadcaster.flush() is True

            msg1 = ws.receive_json()
            assert msg1["type"] == "quotes"
            msg2 = ws.receive_json()
            assert msg2["type"] == "ema_alerts"
            assert len(msg2["alerts"]) == 1
            alert = msg2["alerts"][0]
            assert alert["index_id"] == "NIFTY 50"
            assert alert["ema_period"] == 50
            assert alert["direction"] == "from_above"
            assert alert["direction_label"] == "Testing from above"

        # Persisted in /api/alerts
        res1 = client.get("/api/alerts")
        assert res1.status_code == 200
        body = res1.json()
        assert len(body["alerts"]) == 1
        assert body["alerts"][0]["index_id"] == "NIFTY 50"


def test_ema_alert_manager_excludes_debt_indices(tmp_path):
    app, _ = _build_app(tmp_path)
    ctx = app.state.ctx
    debt_info = next(i for i in ctx.universe if i.tab == "debt" and i.source == "kite")

    start = date(2025, 1, 6)
    closes = [100.0] * 59 + [104.0, 100.2]
    _seed_weekly_bars(ctx.service, debt_info.id, closes, start)
    last_fri = start + timedelta(days=(len(closes) - 1) * 7 + 4)

    now = datetime(last_fri.year, last_fri.month, last_fri.day, 15, 0, tzinfo=IST)
    mgr = EmaAlertManager(ctx.service, ctx.db, clock=lambda: now)
    assert mgr.evaluate([debt_info.id]) == []
    assert mgr.evaluate() == []
