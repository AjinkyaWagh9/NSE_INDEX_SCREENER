from datetime import date, timedelta

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from screener.core.returns import Bar
from screener.core.triggers import detect_price_triggers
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
