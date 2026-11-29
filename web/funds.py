"""Largest ETFs / index funds by AUM for each index (admin-only data), parsed from the
'Index Returns' tab of ETF_Index_Shortlist.xlsx."""
import io
import json
import re
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import openpyxl

SHEET_NAME = "Index Returns"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ERRORS = 50
MAX_ROWS = 2000
MAX_COLS = 50
MAX_UNZIPPED_BYTES = 50 * 1024 * 1024
MAX_LINE_LEN = 300
HEADERS = ("Category", "Index", "Largest ETFs (AUM)", "Largest Index Funds (AUM)", "Data as of")
_FUND_LINE = re.compile(r"^(\d+)\.\s+(.+?)\s+\(₹([\d,]+(?:\.\d+)?)\s*cr\)$")
_EMPTY = {"", "—", "-"}


@dataclass(frozen=True)
class Fund:
    rank: int
    name: str
    aum_cr: float


@dataclass(frozen=True)
class IndexFunds:
    etfs: tuple
    index_funds: tuple
    proxy_note: Optional[str] = None


@dataclass
class FundSnapshot:
    as_of: str
    indices: dict
    warnings: list = field(default_factory=list)

    def fund_count(self) -> int:
        return sum(len(v.etfs) + len(v.index_funds) for v in self.indices.values())

    def to_payload(self) -> dict:
        return {"as_of": self.as_of, "indices": {
            ix: {"etfs": [asdict(f) for f in v.etfs], "index_funds": [asdict(f) for f in v.index_funds],
                 "proxy_note": v.proxy_note}
            for ix, v in self.indices.items()}}

    @classmethod
    def from_payload(cls, payload: dict) -> "FundSnapshot":
        indices = {
            ix: IndexFunds(tuple(Fund(**f) for f in v["etfs"]), tuple(Fund(**f) for f in v["index_funds"]),
                           v.get("proxy_note"))
            for ix, v in payload["indices"].items()}
        return cls(payload["as_of"], indices, [])


class SheetError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:3]))
        self.errors = list(errors)


def _parse_funds(cell, row_no: int, label: str, errors: list[str]) -> tuple:
    funds = []
    for line in str(cell or "").splitlines():
        line = line.strip()
        if line in _EMPTY:
            continue
        m = _FUND_LINE.match(line) if len(line) <= MAX_LINE_LEN else None
        if not m:
            errors.append(f"Row {row_no}, {label}: can't read '{line[:80]}' "
                          f"(expected like '1. Fund name (₹1,234 cr)')")
            continue
        funds.append(Fund(int(m.group(1)), m.group(2).strip(), float(m.group(3).replace(",", ""))))
    return tuple(funds)


def parse_sheet(data: bytes, universe) -> FundSnapshot:
    if len(data) > MAX_UPLOAD_BYTES:
        raise SheetError(["File is larger than 5 MB"])
    if not data.startswith(b"PK\x03\x04"):
        raise SheetError(["Not an .xlsx file"])
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            unzipped = sum(i.file_size for i in zf.infolist())
    except Exception as e:  # noqa: BLE001
        raise SheetError(["Could not open the file as an Excel workbook"]) from e
    if unzipped > MAX_UNZIPPED_BYTES:
        raise SheetError(["File is too large once unzipped"])
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - any parse failure is a user error here
        raise SheetError(["Could not open the file as an Excel workbook"]) from e
    try:
        if SHEET_NAME not in wb.sheetnames:
            raise SheetError([f"No tab named '{SHEET_NAME}'"])
        rows = []
        for r in wb[SHEET_NAME].iter_rows(values_only=True, max_col=MAX_COLS):
            if len(rows) >= MAX_ROWS:
                raise SheetError([f"Sheet has more than {MAX_ROWS} rows"])
            rows.append(r)
    except SheetError:
        raise
    except Exception as e:  # noqa: BLE001 - lazy read-only loading can fail mid-read
        raise SheetError([f"Could not read the '{SHEET_NAME}' tab"]) from e
    finally:
        wb.close()

    header_idx, col = None, {}
    for i, r in enumerate(rows[:20]):
        cells = [str(c).strip() if c is not None else "" for c in r]
        if all(h in cells for h in HEADERS):
            header_idx, col = i, {h: cells.index(h) for h in HEADERS}
            break
    if header_idx is None:
        raise SheetError(["Header row not found; expected columns: " + ", ".join(HEADERS)])

    by_name = {i.display_name: i.id for i in universe}
    errors: list[str] = []
    indices: dict[str, IndexFunds] = {}
    dates: Counter = Counter()
    for row_no, r in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        def cell(h):
            return r[col[h]] if col[h] < len(r) else None
        name = str(cell("Index") or "").strip()
        if not name:
            continue
        ix = by_name.get(name)
        if ix is None:
            errors.append(f"Row {row_no}: index '{name[:80]}' is not one of the app's indices")
        elif ix in indices:
            errors.append(f"Row {row_no}: index '{name[:80]}' appears twice")
        else:
            etfs = _parse_funds(cell("Largest ETFs (AUM)"), row_no, "Largest ETFs", errors)
            funds = _parse_funds(cell("Largest Index Funds (AUM)"), row_no, "Largest Index Funds", errors)
            lines = [ln.strip() for ln in str(cell("Data as of") or "").splitlines() if ln.strip()]
            if lines:
                dates[lines[0][:40]] += 1
            proxy = next((ln for ln in lines[1:] if ln.startswith("Proxy:")), None)
            indices[ix] = IndexFunds(etfs, funds, proxy)
        if len(errors) >= MAX_ERRORS:
            break
    if errors:
        raise SheetError(errors[:MAX_ERRORS])
    if not indices:
        raise SheetError(["No index rows found under the header"])

    missing = [i.display_name for i in universe if i.id not in indices]
    warnings = []
    if not any(v.etfs or v.index_funds for v in indices.values()):
        warnings.append("No funds found in the sheet")
    if missing:
        more = "…" if len(missing) > 10 else ""
        warnings.append(f"{len(missing)} indices not in the sheet: {', '.join(missing[:10])}{more}")
    as_of = dates.most_common(1)[0][0] if dates else "unknown date"
    return FundSnapshot(as_of, indices, warnings)


def diff_snapshots(old: Optional[FundSnapshot], new: FundSnapshot) -> list[str]:
    if old is None:
        return ["First upload"]
    changes = []
    if old.as_of != new.as_of:
        changes.append(f"Data date: {old.as_of} → {new.as_of}")
    common = set(old.indices) & set(new.indices)
    changed = sum(1 for ix in common if old.indices[ix] != new.indices[ix])
    changes.append(f"{changed} indices have different funds or AUM")
    added, removed = set(new.indices) - set(old.indices), set(old.indices) - set(new.indices)
    if added:
        changes.append(f"{len(added)} indices added")
    if removed:
        changes.append(f"{len(removed)} indices removed")
    return changes


class FundsStore:
    """Current + one previous snapshot in app.db; the current one is cached in memory."""

    def __init__(self, db):
        self._db = db
        self._cache: Optional[FundSnapshot] = None
        self._load()

    def _load(self) -> None:
        row = self._db.query_one("SELECT payload_json FROM fund_snapshots WHERE is_current=1 "
                                 "ORDER BY id DESC LIMIT 1")
        self._cache = FundSnapshot.from_payload(json.loads(row["payload_json"])) if row else None

    def current(self) -> Optional[FundSnapshot]:
        return self._cache

    def save(self, snapshot: FundSnapshot, uploaded_by: str) -> None:
        with self._db.transaction():
            self._db.execute("UPDATE fund_snapshots SET is_current=0")
            self._db.insert("INSERT INTO fund_snapshots(as_of, uploaded_by, uploaded_at, payload_json, is_current) "
                            "VALUES (?,?,?,?,1)",
                            (snapshot.as_of, uploaded_by, self._db.clock(), json.dumps(snapshot.to_payload())))
            self._db.execute("DELETE FROM fund_snapshots WHERE id NOT IN "
                             "(SELECT id FROM fund_snapshots ORDER BY id DESC LIMIT 2)")
        self._cache = FundSnapshot.from_payload(snapshot.to_payload())

    def has_previous(self) -> bool:
        return self._db.query_one("SELECT 1 FROM fund_snapshots WHERE is_current=0") is not None

    def rollback(self) -> bool:
        prev = self._db.query_one("SELECT id FROM fund_snapshots WHERE is_current=0 ORDER BY id DESC LIMIT 1")
        if prev is None:
            return False
        with self._db.transaction():
            self._db.execute("DELETE FROM fund_snapshots WHERE is_current=1")
            self._db.execute("UPDATE fund_snapshots SET is_current=1 WHERE id=?", (prev["id"],))
        self._load()
        return True

    def seed_if_empty(self, path: Path, universe) -> bool:
        if self._cache is not None or not Path(path).exists():
            return False
        self.save(parse_sheet(Path(path).read_bytes(), universe), "seed")
        return True
