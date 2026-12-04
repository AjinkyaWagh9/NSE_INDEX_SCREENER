"""Index P/E, P/B and dividend yield from NSE's daily index closing file
(ind_close_all_DDMMYYYY.csv). Fetched automatically each day; an admin can upload
the same CSV by hand when the download is blocked. Shown in the side panel only."""
import csv
import io
import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Optional

import requests

log = logging.getLogger(__name__)

NSE_URL = "https://archives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"
MAX_CSV_BYTES = 1024 * 1024
MAX_LOOKBACK_DAYS = 7          # weekends + a run of holidays
HTTP_TIMEOUT = 15
REQUIRED = ("Index Name", "Index Date", "P/E", "P/B", "Div Yield")
FIELDS = (("pe", "P/E"), ("pb", "P/B"), ("dy", "Div Yield"))
_EMPTY = {"", "-", "–", "—", "NA", "N/A"}

SCHEMA = """CREATE TABLE IF NOT EXISTS valuation(
  id INTEGER PRIMARY KEY CHECK (id = 1), as_of TEXT NOT NULL, source TEXT NOT NULL,
  saved_at REAL NOT NULL, payload_json TEXT NOT NULL)"""


class ValuationError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class ValuationSnapshot:
    as_of: date
    source: str                                   # "nse" (auto-fetched) or the admin's username
    values: dict = field(default_factory=dict)    # index id -> {"pe", "pb", "dy"}
    unmatched: int = 0                            # CSV rows that aren't indices in the app

    def to_payload(self) -> dict:
        return {"as_of": self.as_of.isoformat(), "source": self.source, "values": self.values}

    @classmethod
    def from_payload(cls, p: dict) -> "ValuationSnapshot":
        return cls(date.fromisoformat(p["as_of"]), p["source"], dict(p["values"]))


def _key(name: str) -> str:
    """'Nifty Healthcare Index' and 'NIFTY HEALTHCARE' -> 'niftyhealthcare'."""
    k = re.sub(r"[^a-z0-9]", "", name.lower())
    return k[:-5] if k.endswith("index") else k


def _num(cell: str) -> Optional[float]:
    s = (cell or "").strip()
    if s in _EMPTY:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) and v >= 0 else None


def parse_csv(data: bytes, universe, source: str) -> ValuationSnapshot:
    if len(data) > MAX_CSV_BYTES:
        raise ValuationError(["File is larger than 1 MB"])
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValuationError(["Not a CSV text file"]) from None
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    missing = [h for h in REQUIRED if h not in header]
    if missing:
        raise ValuationError(["This isn't NSE's index closing file (ind_close_all_DDMMYYYY.csv); "
                              "missing columns: " + ", ".join(missing)])
    reader.fieldnames = header
    by_key = {}
    for info in universe:
        by_key.setdefault(_key(info.display_name), info.id)
        by_key.setdefault(_key(info.id), info.id)
    values, dates, unmatched = {}, Counter(), 0
    for row in reader:
        ix = by_key.get(_key(row.get("Index Name") or ""))
        if ix is None:
            unmatched += 1
            continue
        try:
            dates[datetime.strptime((row.get("Index Date") or "").strip(), "%d-%m-%Y").date()] += 1
        except ValueError:
            pass
        vals = {k: _num(row.get(col)) for k, col in FIELDS}
        if any(v is not None for v in vals.values()):
            values[ix] = vals
    if not values:
        raise ValuationError(["No P/E or P/B values for any index in the app were found in this file"])
    if not dates:
        raise ValuationError(["Couldn't read the 'Index Date' column (expected DD-MM-YYYY)"])
    return ValuationSnapshot(dates.most_common(1)[0][0], source, values, unmatched)


def fetch_latest(today: date, universe, session=None) -> ValuationSnapshot:
    """Newest closing file on or before `today`. Raises on network trouble (e.g. NSE blocking
    the server) so the caller can retry later; ValuationError if nothing is published."""
    http = session or requests
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"}
    for back in range(MAX_LOOKBACK_DAYS + 1):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        r = http.get(NSE_URL.format(d=d), headers=headers, timeout=HTTP_TIMEOUT)
        if r.status_code == 404:
            continue
        r.raise_for_status()
        body = r.content
        if not body.lstrip(b"\xef\xbb\xbf").startswith(b"Index Name"):
            raise ValuationError([f"NSE returned something other than the CSV for {d:%d %b %Y}"])
        return parse_csv(body, universe, "nse")
    raise ValuationError([f"No closing file found in the last {MAX_LOOKBACK_DAYS} days"])


class ValuationStore:
    """The latest snapshot in app.db (one row), cached in memory."""

    def __init__(self, db):
        self._db = db
        self._db.execute(SCHEMA)
        row = self._db.query_one("SELECT payload_json FROM valuation WHERE id=1")
        self._cache = ValuationSnapshot.from_payload(json.loads(row["payload_json"])) if row else None

    def current(self) -> Optional[ValuationSnapshot]:
        return self._cache

    def save(self, snap: ValuationSnapshot) -> None:
        payload = json.dumps(snap.to_payload())
        self._db.execute("INSERT INTO valuation(id, as_of, source, saved_at, payload_json) VALUES (1,?,?,?,?) "
                         "ON CONFLICT(id) DO UPDATE SET as_of=excluded.as_of, source=excluded.source, "
                         "saved_at=excluded.saved_at, payload_json=excluded.payload_json",
                         (snap.as_of.isoformat(), snap.source, self._db.clock(), payload))
        self._cache = ValuationSnapshot.from_payload(json.loads(payload))

    def save_if_newer(self, snap: ValuationSnapshot) -> bool:
        """Auto-fetch never replaces a newer (e.g. hand-uploaded) snapshot."""
        cur = self._cache
        if cur is not None and cur.as_of >= snap.as_of:
            return False
        self.save(snap)
        return True

    def for_index(self, index_id: str) -> dict:
        cur = self._cache
        vals = cur.values.get(index_id) if cur else None
        return {"id": index_id, "as_of": cur.as_of.strftime("%d %b %Y") if cur else None,
                "pe": vals.get("pe") if vals else None, "pb": vals.get("pb") if vals else None,
                "dy": vals.get("dy") if vals else None}

    def status(self) -> dict:
        cur = self._cache
        if cur is None:
            return {"as_of": None, "source": None, "count": 0}
        return {"as_of": cur.as_of.strftime("%d %b %Y"), "source": cur.source, "count": len(cur.values)}


def refresh(store: ValuationStore, fetch: Callable[[], ValuationSnapshot]) -> bool:
    """Fetch and keep it if newer. Returns True when the stored snapshot changed."""
    return store.save_if_newer(fetch())
