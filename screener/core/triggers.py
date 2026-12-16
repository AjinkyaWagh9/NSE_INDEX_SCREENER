"""Pure price-level and drawdown trigger detection (ATH, 12M H/L, 2Y Low, -10%/-20% ATH). No I/O."""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional, Sequence

from screener.core.returns import Bar, months_back

TRIGGER_ORDER = (
    "ema_50",
    "ema_200",
    "ath",
    "high_12m",
    "low_12m",
    "low_2y",
    "dd_10",
    "dd_20",
)

TRIGGER_LABELS = {
    "ema_50": "50W EMA",
    "ema_200": "200W EMA",
    "ath": "All-Time High",
    "high_12m": "12M High",
    "low_12m": "12M Low",
    "low_2y": "2Y Low",
    "dd_10": "10% below ATH",
    "dd_20": "20% below ATH",
}


@dataclass(frozen=True)
class PriceTrigger:
    type: str       # ath | high_12m | low_12m | low_2y | dd_10 | dd_20
    label: str
    price: float
    ref_level: float
    dist_pct: float
    tone: str       # pos | neg | warn
    detail: str


def detect_price_triggers(
    bars: Sequence[Bar],
    *,
    today: Optional[date] = None,
    live_price: Optional[float] = None,
) -> tuple[Optional[float], list[PriceTrigger]]:
    """Evaluate ATH, 12M H/L, 2Y Low, and 10%/20% ATH drawdown triggers for one index."""
    daily: list[tuple[date, float]] = [(b.date, float(b.close)) for b in bars if b.close is not None]
    if live_price is not None and today is not None:
        daily = [(d, c) for d, c in daily if d != today]
        daily.append((today, float(live_price)))
    if not daily:
        return None, []
    daily.sort(key=lambda item: item[0])

    as_of, latest = daily[-1]
    if latest <= 0:
        return None, []

    first_date = daily[0][0]
    ath = max(c for _, c in daily)
    if ath <= 0:
        return latest, []

    events: list[PriceTrigger] = []
    drawdown = (latest - ath) / ath

    if len(daily) >= 20 and latest >= ath - 1e-9:
        events.append(PriceTrigger(
            type="ath",
            label=TRIGGER_LABELS["ath"],
            price=round(latest, 2),
            ref_level=round(ath, 2),
            dist_pct=0.0,
            tone="pos",
            detail="At all-time high",
        ))
    elif drawdown <= -0.20:
        events.append(PriceTrigger(
            type="dd_20",
            label=TRIGGER_LABELS["dd_20"],
            price=round(latest, 2),
            ref_level=round(ath, 2),
            dist_pct=round(drawdown, 6),
            tone="neg",
            detail=f"{abs(drawdown) * 100:.1f}% below ATH ({round(ath, 2):,.2f})",
        ))
    elif drawdown <= -0.10:
        events.append(PriceTrigger(
            type="dd_10",
            label=TRIGGER_LABELS["dd_10"],
            price=round(latest, 2),
            ref_level=round(ath, 2),
            dist_pct=round(drawdown, 6),
            tone="warn",
            detail=f"{abs(drawdown) * 100:.1f}% below ATH ({round(ath, 2):,.2f})",
        ))

    cutoff_12m = months_back(as_of, 12)
    if first_date <= cutoff_12m + timedelta(days=15):
        win_12m = [c for d, c in daily if d >= cutoff_12m]
        if win_12m:
            hi_12m = max(win_12m)
            lo_12m = min(win_12m)
            if latest >= hi_12m - 1e-9:
                events.append(PriceTrigger(
                    type="high_12m",
                    label=TRIGGER_LABELS["high_12m"],
                    price=round(latest, 2),
                    ref_level=round(hi_12m, 2),
                    dist_pct=0.0,
                    tone="pos",
                    detail="At 12-month high",
                ))
            if latest <= lo_12m + 1e-9:
                events.append(PriceTrigger(
                    type="low_12m",
                    label=TRIGGER_LABELS["low_12m"],
                    price=round(latest, 2),
                    ref_level=round(lo_12m, 2),
                    dist_pct=0.0,
                    tone="neg",
                    detail="At 12-month low",
                ))

    cutoff_2y = months_back(as_of, 24)
    if first_date <= cutoff_2y + timedelta(days=15):
        win_2y = [c for d, c in daily if d >= cutoff_2y]
        if win_2y:
            lo_2y = min(win_2y)
            if latest <= lo_2y + 1e-9:
                events.append(PriceTrigger(
                    type="low_2y",
                    label=TRIGGER_LABELS["low_2y"],
                    price=round(latest, 2),
                    ref_level=round(lo_2y, 2),
                    dist_pct=0.0,
                    tone="neg",
                    detail="At 2-year low",
                ))

    return round(latest, 2), events
