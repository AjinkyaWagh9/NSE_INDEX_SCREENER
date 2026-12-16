"""Unified triggers snapshot: combines live weekly 50/200 EMA status with price/drawdown triggers."""
from typing import Optional

from screener.core.config import today_ist
from screener.core.ema import DEFAULT_TOUCH_TOLERANCE
from screener.core.triggers import (
    TRIGGER_LABELS,
    TRIGGER_ORDER,
    detect_ema_triggers,
    detect_price_triggers,
)


def _event_dict(ev) -> dict:
    return {
        "type": ev.type,
        "label": ev.label,
        "detail": ev.detail,
        "ref_level": ev.ref_level,
        "dist_pct": ev.dist_pct,
        "tone": ev.tone,
    }


def build_triggers_snapshot(service, ema_alerts=None, *, today=None) -> dict:
    """Return all indices currently hitting at least one EMA, high/low, or drawdown trigger."""
    ref_date = today or today_ist()

    active_ema_periods: dict[str, set[int]] = {}
    week_key: Optional[str] = None
    tolerance = DEFAULT_TOUCH_TOLERANCE
    if ema_alerts is not None:
        week_key = ema_alerts.current_week_key()
        tolerance = ema_alerts.tolerance
        for a in ema_alerts.recent(limit=200):
            if a.get("week_key") != week_key:
                continue
            active_ema_periods.setdefault(a["index_id"], set()).add(int(a["ema_period"]))

    rows: list[dict] = []
    counts: dict[str, int] = {t: 0 for t in TRIGGER_ORDER}
    order_idx = {t: i for i, t in enumerate(TRIGGER_ORDER)}

    for info in service.universe:
        if info.source == "none" or info.category == "Debt":
            continue
        try:
            _, bars, live_price = service.bars_and_live(info.id, ref_date)
        except KeyError:
            continue

        ema_events = detect_ema_triggers(
            bars,
            today=ref_date,
            live_price=live_price,
            tolerance=tolerance,
            active_periods=tuple(active_ema_periods.get(info.id, ())),
        )
        latest_price, price_events = detect_price_triggers(
            bars, today=ref_date, live_price=live_price
        )

        events = [_event_dict(ev) for ev in (*ema_events, *price_events)]
        if not events:
            continue

        events.sort(key=lambda e: order_idx.get(e["type"], 99))
        for t in {e["type"] for e in events}:
            if t in counts:
                counts[t] += 1

        rows.append({
            "index_id": info.id,
            "index_name": info.display_name,
            "category": info.category,
            "source": info.source,
            "price": latest_price,
            "events": events,
        })

    rows.sort(key=lambda r: (-len(r["events"]), r["index_name"]))
    return {
        "as_of": ref_date.isoformat(),
        "week_key": week_key,
        "counts": {"all": len(rows), **counts},
        "triggers": rows,
        "labels": TRIGGER_LABELS,
    }
