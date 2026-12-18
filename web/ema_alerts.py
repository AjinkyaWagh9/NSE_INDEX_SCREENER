"""Weekly 50/200 EMA alert evaluation, SQLite persistence, and per-week deduplication."""
import threading
from datetime import datetime
from typing import Callable, Iterable, Optional

from screener.core.config import now_ist
from screener.core.ema import (
    DEFAULT_TOUCH_TOLERANCE,
    EMA_PERIODS,
    detect_weekly_ema_touches,
    iso_week_key,
)
from web.db import Database

# (direction, crossed) -> label. "Testing" = moved into the +/- band without crossing the EMA.
DIRECTION_LABELS = {
    ("from_below", True): "Crossed above",
    ("from_below", False): "Testing from below",
    ("from_above", True): "Crossed below",
    ("from_above", False): "Testing from above",
}


def direction_label(direction: str, crossed: bool) -> str:
    return DIRECTION_LABELS.get((direction, bool(crossed)), direction)


def _alert_dict(row) -> dict:
    direction = row["direction"]
    return {
        "id": row["id"],
        "index_id": row["index_id"],
        "index_name": row["index_name"],
        "category": row["category"],
        "ema_period": row["ema_period"],
        "week_key": row["week_key"],
        "direction": direction,
        "direction_label": direction_label(direction, row["crossed"]),
        "crossed": bool(row["crossed"]),
        "price": row["price"],
        "ema_value": row["ema_value"],
        "prev_week_close": row["prev_week_close"],
        "prev_week_ema": row["prev_week_ema"],
        "dist_pct": row["dist_pct"],
        "triggered_at": row["triggered_at"],
        "triggered_iso": row["triggered_iso"],
    }


class EmaAlertManager:
    def __init__(
        self,
        service,
        db: Database,
        *,
        clock: Callable[[], datetime] = now_ist,
        tolerance: float = DEFAULT_TOUCH_TOLERANCE,
        periods: tuple[int, ...] = EMA_PERIODS,
    ):
        self._service = service
        self._db = db
        self._clock = clock
        self.tolerance = tolerance
        self.periods = periods
        self._lock = threading.Lock()
        rows = self._db.query("SELECT index_id, ema_period, week_key, direction FROM ema_alerts")
        self._seen: set[tuple[str, int, str, str]] = {
            (r["index_id"], int(r["ema_period"]), r["week_key"], r["direction"]) for r in rows
        }

    def current_week_key(self) -> str:
        return iso_week_key(self._clock().date())

    def recent(self, limit: int = 50) -> list[dict]:
        capped = max(1, min(int(limit), 200))
        rows = self._db.query(
            "SELECT id, index_id, index_name, category, ema_period, week_key, direction, "
            "crossed, price, ema_value, prev_week_close, prev_week_ema, dist_pct, "
            "triggered_at, triggered_iso FROM ema_alerts ORDER BY id DESC LIMIT ?",
            (capped,),
        )
        return [_alert_dict(r) for r in rows]

    def evaluate(self, index_ids: Optional[Iterable[str]] = None) -> list[dict]:
        """Evaluate weekly 50/200 EMA touches for target indices and persist new alerts."""
        now = self._clock()
        today = now.date()
        ts = self._db.clock()
        iso = now.isoformat()
        targets = (
            [i.id for i in self._service.universe]
            if index_ids is None
            else list(dict.fromkeys(index_ids))
        )

        created: list[dict] = []
        for ix in targets:
            try:
                info, bars, live_price = self._service.bars_and_live(ix, today)
            except KeyError:
                continue
            if info.source == "none" or info.tab == "debt" or not bars:
                continue
            touches = detect_weekly_ema_touches(
                bars,
                today=today,
                live_price=live_price,
                periods=self.periods,
                tolerance=self.tolerance,
            )
            for t in touches:
                key = (info.id, t.ema_period, t.week_key, t.direction)
                with self._lock:
                    if key in self._seen:
                        continue
                    with self._db.transaction():
                        existing = self._db.query_one(
                            "SELECT 1 FROM ema_alerts "
                            "WHERE index_id=? AND ema_period=? AND week_key=? AND direction=?",
                            key,
                        )
                        if existing is not None:
                            self._seen.add(key)
                            continue
                        price = round(t.price, 2)
                        ema_val = round(t.ema_value, 2)
                        prev_close = round(t.prev_week_close, 2)
                        prev_ema = round(t.prev_week_ema, 2)
                        dist_pct = round(t.dist_pct, 6)
                        row_id = self._db.insert(
                            "INSERT INTO ema_alerts(index_id, index_name, category, ema_period, "
                            "week_key, direction, crossed, price, ema_value, prev_week_close, "
                            "prev_week_ema, dist_pct, triggered_at, triggered_iso) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                info.id,
                                info.display_name,
                                info.category,
                                t.ema_period,
                                t.week_key,
                                t.direction,
                                1 if t.crossed else 0,
                                price,
                                ema_val,
                                prev_close,
                                prev_ema,
                                dist_pct,
                                ts,
                                iso,
                            ),
                        )
                    self._seen.add(key)
                    created.append(
                        {
                            "id": row_id,
                            "index_id": info.id,
                            "index_name": info.display_name,
                            "category": info.category,
                            "ema_period": t.ema_period,
                            "week_key": t.week_key,
                            "direction": t.direction,
                            "direction_label": direction_label(t.direction, t.crossed),
                            "crossed": t.crossed,
                            "price": price,
                            "ema_value": ema_val,
                            "prev_week_close": prev_close,
                            "prev_week_ema": prev_ema,
                            "dist_pct": dist_pct,
                            "triggered_at": ts,
                            "triggered_iso": iso,
                        }
                    )
        return created
