"""Pure weekly-bar aggregation and 50/200 EMA touch detection. No I/O, no Qt."""
from dataclasses import dataclass
from datetime import date
from typing import Optional, Sequence

from screener.core.returns import Bar

EMA_PERIODS = (50, 200)
DEFAULT_TOUCH_TOLERANCE = 0.005  # +/- 0.5% around the EMA


@dataclass(frozen=True)
class WeeklyBar:
    week_key: str   # ISO year-week, e.g. "2026-W50"
    end_date: date
    close: float


@dataclass(frozen=True)
class EmaTouch:
    ema_period: int
    week_key: str
    direction: str          # "from_below" | "from_above"
    price: float
    ema_value: float
    prev_week_close: float
    prev_week_ema: float
    dist_pct: float         # (price - ema_value) / ema_value
    crossed: bool


def iso_week_key(d: date) -> str:
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"


def aggregate_weekly_bars(
    bars: Sequence[Bar],
    today: Optional[date] = None,
    live_price: Optional[float] = None,
) -> list[WeeklyBar]:
    """Group daily bars into chronological ISO weeks using each week's final close.
    If live_price and today are given, today's live price updates/appends the latest day."""
    daily: list[tuple[date, float]] = [(b.date, b.close) for b in bars if b.close is not None]
    if live_price is not None and today is not None:
        daily = [(d, c) for d, c in daily if d != today]
        daily.append((today, float(live_price)))
    if not daily:
        return []
    daily.sort(key=lambda item: item[0])

    weeks: list[WeeklyBar] = []
    cur_key: Optional[str] = None
    cur_end: Optional[date] = None
    cur_close: float = 0.0
    for d, c in daily:
        wk = iso_week_key(d)
        if wk != cur_key:
            if cur_key is not None and cur_end is not None:
                weeks.append(WeeklyBar(cur_key, cur_end, cur_close))
            cur_key = wk
        cur_end = d
        cur_close = c
    if cur_key is not None and cur_end is not None:
        weeks.append(WeeklyBar(cur_key, cur_end, cur_close))
    return weeks


def compute_ema_series(closes: Sequence[float], period: int) -> list[Optional[float]]:
    """Standard SMA-seeded EMA series with multiplier 2 / (period + 1)."""
    if period <= 0:
        raise ValueError("period must be positive")
    n = len(closes)
    out: list[Optional[float]] = [None] * n
    if n < period:
        return out
    ema = sum(closes[:period]) / period
    out[period - 1] = ema
    k = 2.0 / (period + 1)
    for i in range(period, n):
        ema = closes[i] * k + ema * (1.0 - k)
        out[i] = ema
    return out


def _prior_direction(weeks: Sequence[WeeklyBar], ema_series: Sequence[Optional[float]],
                     curr_close: float, prev_close: float) -> Optional[str]:
    """Determine side relative to EMA from the previous completed week (walking back on exact ties)."""
    for idx in range(len(weeks) - 2, -1, -1):
        ema_val = ema_series[idx]
        if ema_val is None:
            break
        diff = weeks[idx].close - ema_val
        if abs(diff) > 1e-12:
            return "from_above" if diff > 0 else "from_below"
    if abs(curr_close - prev_close) > 1e-12:
        return "from_above" if curr_close < prev_close else "from_below"
    return None


def detect_weekly_ema_touches(
    bars: Sequence[Bar],
    today: Optional[date] = None,
    live_price: Optional[float] = None,
    *,
    periods: Sequence[int] = EMA_PERIODS,
    tolerance: float = DEFAULT_TOUCH_TOLERANCE,
) -> list[EmaTouch]:
    """Detect whether the latest weekly close/live price touches or crosses any weekly EMA.
    Requires at least `period` weekly bars (and >= 2 weeks overall) for each EMA period."""
    weeks = aggregate_weekly_bars(bars, today=today, live_price=live_price)
    if len(weeks) < 2:
        return []

    closes = [w.close for w in weeks]
    curr_week = weeks[-1]
    prev_week = weeks[-2]
    curr_close = curr_week.close
    prev_close = prev_week.close

    touches: list[EmaTouch] = []
    for period in periods:
        if len(weeks) < period:
            continue
        ema_series = compute_ema_series(closes, period)
        curr_ema = ema_series[-1]
        if curr_ema is None or curr_ema <= 0:
            continue
        prev_ema = ema_series[-2] if ema_series[-2] is not None else curr_ema
        if prev_ema <= 0:
            continue

        dist_pct = (curr_close - curr_ema) / curr_ema
        prev_dist_pct = (prev_close - prev_ema) / prev_ema

        crossed_above = prev_close < prev_ema and curr_close >= curr_ema
        crossed_below = prev_close > prev_ema and curr_close <= curr_ema
        in_band = abs(dist_pct) <= tolerance

        direction: Optional[str] = None
        crossed = False
        if crossed_above:
            direction = "from_below"
            crossed = True
        elif crossed_below:
            direction = "from_above"
            crossed = True
        elif in_band:
            side = _prior_direction(weeks, ema_series, curr_close, prev_close)
            was_outside_band = abs(prev_dist_pct) > tolerance
            if side == "from_below" and (curr_close >= prev_close or was_outside_band):
                direction = "from_below"
            elif side == "from_above" and (curr_close <= prev_close or was_outside_band):
                direction = "from_above"

        if direction is not None:
            touches.append(
                EmaTouch(
                    ema_period=period,
                    week_key=curr_week.week_key,
                    direction=direction,
                    price=curr_close,
                    ema_value=curr_ema,
                    prev_week_close=prev_close,
                    prev_week_ema=prev_ema,
                    dist_pct=dist_pct,
                    crossed=crossed,
                )
            )
    return touches
