"""Qt-free orchestration: history fill-in, AMFI refresh, live quotes -> table rows.
Used unchanged by the desktop app and, later, the web backend."""
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Optional

from screener.core.config import HISTORY_MONTHS, HISTORY_PAD_DAYS, IST, MARKET_CLOSE
from screener.core.db import BarRepository
from screener.core.kite_client import Quote, TokenError
from screener.core.returns import PERIODS, Bar, ReturnSet, compute_returns, months_back
from screener.core.universe import IndexInfo

log = logging.getLogger(__name__)

# A live quote whose own previous close disagrees with our stored previous-session close by more than
# this is treated as stale (seen with Kite debt-index ticks replaying a year-old session) and ignored.
STALE_PREV_CLOSE_TOL = 0.005


@dataclass
class RowData:
    info: IndexInfo
    result: ReturnSet
    note: str          # source description shown as a tooltip

    def to_dict(self) -> dict:
        """JSON-ready row for a web API (dates as ISO strings, returns as fractions)."""
        i, r = self.info, self.result
        return {
            "id": i.id, "name": i.display_name, "tab": i.tab, "category": i.category,
            "source": i.source, "etfs": list(i.etfs), "index_funds": list(i.index_funds),
            "as_of": r.as_of.isoformat() if r.as_of else None, "live": r.live,
            "latest": r.latest, "note": self.note,
            "returns": {"gap": r.gap, "day": r.day, **{p: r.periods[p] for p in PERIODS}},
        }


def _quote_date(q: Quote) -> Optional[date]:
    ts = q.timestamp
    if ts is None:
        return None
    return ts.date() if ts.tzinfo is None else ts.astimezone(IST).date()  # Kite sends naive IST


def _prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


class ScreenerService:
    def __init__(self, universe: list[IndexInfo], store: BarRepository):
        self.universe = universe
        self.store = store
        self._by_id = {i.id: i for i in universe}
        self._by_token = {i.kite_instrument_token: i.id for i in universe
                          if i.source == "kite" and i.kite_instrument_token}
        self._bars: dict[str, list[Bar]] = {}
        self._quotes: dict[str, Quote] = {}
        self._stale_logged: set[tuple[str, Optional[date]]] = set()

    # ---------- history ----------
    def kite_tokens(self) -> list[int]:
        return list(self._by_token)

    def backfill_kite(self, client, today: date,
                      progress: Callable[[int, int], None] = lambda done, total: None) -> list[str]:
        todo = [i for i in self.universe if i.source == "kite"]
        first_start = months_back(today, HISTORY_MONTHS) - timedelta(days=HISTORY_PAD_DAYS)
        end = today - timedelta(days=1)
        failed = []
        for n, info in enumerate(todo, 1):
            last = self.store.last_date(info.id)
            hist_from = self.store.history_start(info.id)
            ranges = []
            if last is None:
                if first_start <= end:
                    ranges.append((first_start, end))
            else:
                # If history was never pulled back to first_start (e.g. upgrading 5Y -> 15Y DB), fetch earlier bars once.
                if hist_from is None or hist_from > first_start:
                    first = self.store.first_date(info.id)
                    back_end = min(end, first - timedelta(days=1)) if first else end
                    if first_start <= back_end:
                        ranges.append((first_start, back_end))
                # Re-fetch the last stored day so a self-captured close is replaced by Kite's official one.
                if last <= end:
                    ranges.append((last, end))
            try:
                for start, stop in ranges:
                    bars = client.daily_bars(info.kite_instrument_token, start, stop)
                    self.store.upsert_bars(info.id, bars, "kite")
                    self._bars.pop(info.id, None)
                if hist_from is None or first_start < hist_from:
                    self.store.set_history_start(info.id, first_start)
            except TokenError:
                raise
            except Exception:  # noqa: BLE001 - one index must not stop the others
                log.exception("history fill-in failed for %s", info.id)
                failed.append(info.id)
            progress(n, len(todo))
        return failed

    def refresh_amfi(self, fetch: Callable[[int], list[Bar]]) -> list[str]:
        failed = []
        for info in self.universe:
            if info.source != "amfi":
                continue
            try:
                self.store.upsert_bars(info.id, fetch(info.nav_scheme_code), "amfi")
                self._bars.pop(info.id, None)
            except OSError as e:  # network trouble (requests errors are OSErrors): no traceback needed
                log.warning("AMFI refresh failed for %s: %s", info.id, e)
                failed.append(info.id)
            except Exception:  # noqa: BLE001
                log.exception("AMFI refresh failed for %s", info.id)
                failed.append(info.id)
        return failed

    # ---------- live ----------
    def _cached_bars(self, index_id: str) -> list[Bar]:
        bars = self._bars.get(index_id)
        if bars is None:
            bars = self._bars[index_id] = self.store.bars(index_id)
        return bars

    def _is_stale_quote(self, index_id: str, q: Quote) -> bool:
        """True when the quote's previous close doesn't match our stored previous-session close."""
        if not q.prev_close:
            return False
        qd = _quote_date(q)
        prev_bar = next((b for b in reversed(self._cached_bars(index_id))
                         if qd is None or b.date < qd), None)
        if prev_bar is None or not prev_bar.close:
            return False
        if qd is not None and prev_bar.date != _prev_weekday(qd):
            return False  # stored history not up to the previous session yet; can't compare, trust the feed
        mismatch = abs(q.prev_close / prev_bar.close - 1)
        if mismatch <= STALE_PREV_CLOSE_TOL:
            return False
        key = (index_id, qd)
        if key not in self._stale_logged:
            self._stale_logged.add(key)
            log.warning("Ignoring stale live quote for %s: feed prev close %.2f vs stored %s close %.2f "
                        "(%.2f%% off), last price %.2f", index_id, q.prev_close, prev_bar.date,
                        prev_bar.close, mismatch * 100, q.last_price)
        return True

    def apply_quotes(self, quotes: Iterable[Quote]) -> set[str]:
        changed = set()
        for q in quotes:
            ix = self._by_token.get(q.instrument_token)
            if ix and self._is_stale_quote(ix, q):
                if self._quotes.pop(ix, None) is not None:
                    changed.add(ix)
                continue
            if ix:
                old_q = self._quotes.get(ix)
                if old_q is None or old_q.last_price != q.last_price:
                    self._quotes[ix] = q
                    changed.add(ix)
                else:
                    self._quotes[ix] = q
        return changed

    def capture_closes(self, now: datetime) -> int:
        """After 15:30 IST, store today's close from each index's last quote."""
        now = now.astimezone(IST)
        if now.time() < MARKET_CLOSE:
            return 0
        today, n = now.date(), 0
        for ix, q in self._quotes.items():
            if _quote_date(q) == today:
                self.store.upsert_bars(ix, [Bar(today, q.open, q.last_price)], "kite")
                self._bars.pop(ix, None)
                n += 1
        return n

    def bars_and_live(self, index_id: str, today: date) -> tuple[IndexInfo, list[Bar], Optional[float]]:
        """Cached daily bars and today's live price (or None) for an index."""
        info = self._by_id[index_id]
        bars = self._bars.get(index_id)
        if bars is None:
            bars = self._bars[index_id] = self.store.bars(index_id)
        q = self._quotes.get(index_id)
        live = q is not None and _quote_date(q) == today and q.last_price is not None
        return info, bars, (q.last_price if live else None)

    # ---------- rows ----------
    def row(self, index_id: str, today: date) -> RowData:
        info = self._by_id[index_id]
        bars = self._bars.get(index_id)
        if bars is None:
            bars = self._bars[index_id] = self.store.bars(index_id)
        q = self._quotes.get(index_id)
        live = q is not None and _quote_date(q) == today
        res = compute_returns(
            bars,
            today,
            q.last_price if live else None,
            q.open if live else None,
            q.prev_close if live else None,
        )
        return RowData(info, res, self._note(info, res))

    def rows(self, today: date) -> list[RowData]:
        return [self.row(i.id, today) for i in self.universe]

    def history(self, index_id: str, today: date) -> dict:
        """Daily [iso_date, open, close] bars for charting, appending today's live price if available."""
        if index_id not in self._by_id:
            raise KeyError(index_id)
        info = self._by_id[index_id]
        bars = self._bars.get(index_id)
        if bars is None:
            bars = self._bars[index_id] = self.store.bars(index_id)
        q = self._quotes.get(index_id)
        live = q is not None and _quote_date(q) == today
        pts = [[b.date.isoformat(), b.open, b.close] for b in bars]
        if live and q.last_price is not None:
            iso = today.isoformat()
            if pts and pts[-1][0] == iso:
                pts[-1] = [iso, q.open if q.open is not None else pts[-1][1], q.last_price]
            else:
                pts.append([iso, q.open, q.last_price])
        return {
            "id": info.id,
            "name": info.display_name,
            "category": info.category,
            "source": info.source,
            "live": live,
            "bars": pts,
        }

    @staticmethod
    def _note(info: IndexInfo, res: ReturnSet) -> str:
        when = res.as_of.strftime("%d %b %Y") if res.as_of else "no data yet"
        if info.source == "amfi":
            return f"NAV of {info.nav_fund_name} · {when}"
        if info.source == "none":
            return "No data source for this index"
        return "Live (Kite)" if res.live else f"Last close · {when}"
