"""Unified triggers snapshot: combines weekly 50/200 EMA alerts with price/drawdown triggers."""
from typing import Optional

from screener.core.config import today_ist
from screener.core.triggers import TRIGGER_LABELS, TRIGGER_ORDER, detect_price_triggers


def _ema_event(alert: dict) -> dict:
    period = int(alert["ema_period"])
    direction = alert["direction"]
    crossed = bool(alert.get("crossed"))
    if direction == "from_below":
        tone = "pos"
    elif crossed:
        tone = "neg"
    else:
        tone = "warn"
    ema_val = alert["ema_value"]
    return {
        "type": f"ema_{period}",
        "label": f"{period}W EMA",
        "detail": f"{alert['direction_label']} ({ema_val:,.2f})",
        "ref_level": ema_val,
        "dist_pct": alert["dist_pct"],
        "tone": tone,
    }


def build_triggers_snapshot(service, ema_alerts=None, *, today=None) -> dict:
    """Return all indices currently hitting at least one EMA, high/low, or drawdown trigger."""
    ref_date = today or today_ist()

    ema_by_index: dict[str, list[dict]] = {}
    ema_price_by_index: dict[str, float] = {}
    week_key: Optional[str] = None
    if ema_alerts is not None:
        week_key = ema_alerts.current_week_key()
        for a in ema_alerts.recent(limit=200):
            if a.get("week_key") != week_key:
                continue
            ix = a["index_id"]
            ema_by_index.setdefault(ix, []).append(_ema_event(a))
            if ix not in ema_price_by_index and a.get("price") is not None:
                ema_price_by_index[ix] = a["price"]

    rows: list[dict] = []
    counts: dict[str, int] = {t: 0 for t in TRIGGER_ORDER}

    for info in service.universe:
        if info.source == "none":
            continue
        try:
            _, bars, live_price = service.bars_and_live(info.id, ref_date)
        except KeyError:
            continue
        latest_price, price_events = detect_price_triggers(
            bars, today=ref_date, live_price=live_price
        )
        events = list(ema_by_index.get(info.id, ()))
        for ev in price_events:
            events.append({
                "type": ev.type,
                "label": ev.label,
                "detail": ev.detail,
                "ref_level": ev.ref_level,
                "dist_pct": ev.dist_pct,
                "tone": ev.tone,
            })
        if not events:
            continue

        order_idx = {t: i for i, t in enumerate(TRIGGER_ORDER)}
        events.sort(key=lambda e: order_idx.get(e["type"], 99))
        seen_types = {e["type"] for e in events}
        for t in seen_types:
            if t in counts:
                counts[t] += 1

        rows.append({
            "index_id": info.id,
            "index_name": info.display_name,
            "category": info.category,
            "source": info.source,
            "price": latest_price if latest_price is not None else ema_price_by_index.get(info.id),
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
