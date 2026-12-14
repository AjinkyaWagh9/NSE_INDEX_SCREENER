from datetime import date, timedelta

import pytest

from screener.core.ema import (
    aggregate_weekly_bars,
    compute_ema_series,
    detect_weekly_ema_touches,
)
from screener.core.returns import Bar


def _weekly_daily_bars(weekly_closes: list[float], start_monday: date = date(2020, 1, 6)) -> list[Bar]:
    """Generate Mon + Fri daily bars for each week so aggregate_weekly_bars produces weekly_closes."""
    bars = []
    for w, close in enumerate(weekly_closes):
        mon = start_monday + timedelta(days=w * 7)
        fri = mon + timedelta(days=4)
        bars.append(Bar(mon, close * 0.99, close * 0.995))
        bars.append(Bar(fri, close * 0.995, close))
    return bars


def test_aggregate_weekly_bars_uses_last_day_and_live_price():
    bars = [
        Bar(date(2026, 11, 30), 100.0, 101.0),  # Mon W49
        Bar(date(2026, 12, 2), 101.0, 103.0),   # Wed W49
        Bar(date(2026, 12, 4), 103.0, 105.0),   # Fri W49
        Bar(date(2026, 12, 7), 105.0, 106.0),   # Mon W50
    ]
    weeks = aggregate_weekly_bars(bars, today=date(2026, 12, 8), live_price=108.5)
    assert [(w.week_key, w.end_date, w.close) for w in weeks] == [
        ("2026-W49", date(2026, 12, 4), 105.0),
        ("2026-W50", date(2026, 12, 8), 108.5),
    ]

    # Live price replaces today's stored bar rather than duplicating it
    bars_with_today = bars + [Bar(date(2026, 12, 8), 106.0, 107.0)]
    weeks2 = aggregate_weekly_bars(bars_with_today, today=date(2026, 12, 8), live_price=109.0)
    assert weeks2[-1].close == 109.0


def test_compute_ema_series_matches_sma_seed_and_smoothing():
    closes = [10.0, 12.0, 14.0, 16.0, 18.0]
    ema = compute_ema_series(closes, 3)
    assert ema[:2] == [None, None]
    assert ema[2] == pytest.approx(12.0)  # SMA(10,12,14)
    k = 2.0 / (3 + 1)  # 0.5
    assert ema[3] == pytest.approx(16.0 * k + 12.0 * (1 - k))
    assert ema[4] == pytest.approx(18.0 * k + ema[3] * (1 - k))


def test_skips_periods_without_enough_weekly_history():
    # 49 weeks -> neither 50 nor 200 EMA
    bars_49 = _weekly_daily_bars([100.0] * 49)
    assert detect_weekly_ema_touches(bars_49) == []

    # 60 weeks -> evaluates 50 EMA, skips 200 EMA
    closes_60 = [100.0] * 59 + [100.2]
    bars_60 = _weekly_daily_bars(closes_60)
    # Force prev week clearly above 50 EMA so last week falling to 100.2 triggers 50 EMA only
    closes_60 = [100.0] * 58 + [103.0, 100.2]
    bars_60 = _weekly_daily_bars(closes_60)
    touches = detect_weekly_ema_touches(bars_60)
    assert [t.ema_period for t in touches] == [50]
    assert touches[0].direction == "from_above"


def test_detects_touch_from_above_within_band_and_cross():
    # 59 weeks flat at 100, week 60 rises to 104 (above EMA), week 61 falls to 100.3 (+0.1% above EMA)
    closes = [100.0] * 59 + [104.0, 100.3]
    bars = _weekly_daily_bars(closes)
    touches = detect_weekly_ema_touches(bars, periods=(50,))
    assert len(touches) == 1
    t = touches[0]
    assert t.ema_period == 50
    assert t.direction == "from_above"
    assert t.crossed is False
    assert abs(t.dist_pct) <= 0.005

    # Big drop crossing below EMA from above (beyond -0.5% band) still triggers as crossed=True
    closes_cross = [100.0] * 59 + [104.0, 98.0]
    touches_cross = detect_weekly_ema_touches(_weekly_daily_bars(closes_cross), periods=(50,))
    assert len(touches_cross) == 1
    assert touches_cross[0].direction == "from_above"
    assert touches_cross[0].crossed is True


def test_detects_touch_from_below_within_band_and_cross():
    # 59 weeks flat at 100, week 60 drops to 96 (below EMA), week 61 rallies to 99.7 (within -0.5%)
    closes = [100.0] * 59 + [96.0, 99.7]
    touches = detect_weekly_ema_touches(_weekly_daily_bars(closes), periods=(50,))
    assert len(touches) == 1
    assert touches[0].direction == "from_below"
    assert touches[0].crossed is False

    # Sharp rally crossing above EMA from below (beyond +0.5% band)
    closes_cross = [100.0] * 59 + [96.0, 103.0]
    touches_cross = detect_weekly_ema_touches(_weekly_daily_bars(closes_cross), periods=(50,))
    assert len(touches_cross) == 1
    assert touches_cross[0].direction == "from_below"
    assert touches_cross[0].crossed is True


def test_does_not_false_trigger_when_already_in_band_and_moving_away():
    # Week 60 was +0.2% above EMA (already inside 0.5% band), week 61 bounces higher to +0.45%
    closes = [100.0] * 59 + [100.2, 100.46]
    ema_series = compute_ema_series(closes, 50)
    assert abs((closes[-2] - ema_series[-2]) / ema_series[-2]) < 0.005
    assert abs((closes[-1] - ema_series[-1]) / ema_series[-1]) < 0.005
    assert detect_weekly_ema_touches(_weekly_daily_bars(closes), periods=(50,)) == []

    # Mirror: Week 60 was -0.2% below EMA, week 61 drops lower to -0.45%
    closes_down = [100.0] * 59 + [99.8, 99.54]
    assert detect_weekly_ema_touches(_weekly_daily_bars(closes_down), periods=(50,)) == []


def test_detects_200_ema_touch_with_live_quote():
    closes = [100.0] * 204 + [105.0]
    bars = _weekly_daily_bars(closes, start_monday=date(2022, 1, 3))
    last_bar_date = bars[-1].date
    next_week_mon = last_bar_date + timedelta(days=3)
    touches = detect_weekly_ema_touches(
        bars,
        today=next_week_mon,
        live_price=100.1,
        periods=(50, 200),
    )
    periods = {t.ema_period for t in touches}
    assert 200 in periods
    assert all(t.direction == "from_above" for t in touches)
