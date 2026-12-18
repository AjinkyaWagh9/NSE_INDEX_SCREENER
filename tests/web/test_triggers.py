from datetime import date, timedelta

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from screener.core.returns import Bar
from screener.core.triggers import detect_ema_triggers, detect_price_triggers
from web.app import create_app
from web.settings import Settings


def _make_bars(closes: list[float], end_date: date = date(2026, 12, 16)) -> list[Bar]:
    n = len(closes)
    return [
        Bar(date=end_date - timedelta(days=(n - 1 - i) * 7), open=c, close=c)
        for i, c in enumerate(closes)
    ]


def test_detect_ath_and_12m_high():
    # 110 weekly bars (~2+ years), ending at a new all-time high
    closes = [100.0 + i * 0.5 for i in range(110)]
    latest, events = detect_price_triggers(closes and _make_bars(closes))
    assert latest == closes[-1]
    types = {e.type for e in events}
    assert "ath" in types
    assert "high_12m" in types
    assert "dd_10" not in types
    assert "dd_20" not in types


def test_detect_10_and_20_below_ath_and_lows():
    # Peak at 200, then drop to 176 (-12% -> dd_10), then drop to 150 (-25% -> dd_20 + lows)
    closes = [170.0] * 60 + [200.0] * 20 + [180.0] * 30
    bars = _make_bars(closes, end_date=date(2026, 12, 15))

    _, events_12 = detect_price_triggers(bars, today=date(2026, 12, 16), live_price=176.0)
    assert {e.type for e in events_12} == {"dd_10"}

    _, events_25 = detect_price_triggers(bars, today=date(2026, 12, 16), live_price=150.0)
    assert {"dd_20", "low_12m", "low_2y"}.issubset({e.type for e in events_25})


def test_detect_ema_triggers_below_and_active_above():
    # 210 weekly bars: steady at 100, then drop to 80 (below both 50W and 200W EMA)
    closes_below = [100.0] * 205 + [80.0] * 5
    bars_below = _make_bars(closes_below)
    ev_below = detect_ema_triggers(bars_below)
    by_type = {e.type: e for e in ev_below}
    assert "ema_50" in by_type and by_type["ema_50"].tone == "neg" and by_type["ema_50"].dist_pct < 0
    assert "ema_200" in by_type and by_type["ema_200"].tone == "neg" and by_type["ema_200"].dist_pct < 0

    # Active this week (e.g. touched earlier in week) and now above 200W EMA -> tone must be "pos"
    closes_above = [100.0] * 209 + [105.0]
    bars_above = _make_bars(closes_above)
    ev_above = detect_ema_triggers(bars_above, active_periods=(200,))
    assert len(ev_above) == 1
    assert ev_above[0].type == "ema_200"
    assert ev_above[0].tone == "pos"
    assert ev_above[0].dist_pct > 0
    assert "above" in ev_above[0].detail.lower()


def test_triggers_endpoint_returns_grouped_snapshot(tmp_path):
    env = {
        "SCREENER_DATA_DIR": str(tmp_path),
        "ADMIN_SESSION_SECRET": "x" * 32,
        "KITE_TOKEN_KEY": Fernet.generate_key().decode(),
        "SCREENER_ENV": "dev",
        "FAKE_FEED": "0",
    }
    app = create_app(Settings.from_env(env), start_background=False)
    with TestClient(app, base_url="https://testserver") as client:
        r = client.get("/api/triggers")
        assert r.status_code == 200
        data = r.json()
        assert "counts" in data
        assert "triggers" in data
        assert "all" in data["counts"]
        assert "ema_50" in data["counts"]
        assert "ath" in data["counts"]
        debt_ids = {i.id for i in app.state.ctx.universe if i.tab == "debt"}
        assert debt_ids
        assert all(r["index_id"] not in debt_ids for r in data["triggers"])


def test_triggers_exclude_debt_indices_even_when_hitting_trigger(tmp_path):
    from datetime import date, timedelta
    from screener.core.returns import Bar
    from web.triggers import build_triggers_snapshot

    env = {
        "SCREENER_DATA_DIR": str(tmp_path),
        "ADMIN_SESSION_SECRET": "x" * 32,
        "KITE_TOKEN_KEY": Fernet.generate_key().decode(),
        "SCREENER_ENV": "dev",
        "FAKE_FEED": "0",
    }
    app = create_app(Settings.from_env(env), start_background=False)
    ctx = app.state.ctx
    debt_info = next(i for i in ctx.universe if i.tab == "debt" and i.source == "kite")

    start = date(2025, 1, 6)
    closes = [100.0] * 59 + [104.0, 100.2]
    bars = [Bar(start + timedelta(days=w * 7 + 4), c, c) for w, c in enumerate(closes)]
    ctx.service.store.upsert_bars(debt_info.id, bars, debt_info.source)
    ctx.service._bars.pop(debt_info.id, None)

    snap = build_triggers_snapshot(ctx.service, today=bars[-1].date)
    assert all(r["index_id"] != debt_info.id for r in snap["triggers"])
