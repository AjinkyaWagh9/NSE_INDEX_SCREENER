import io

import openpyxl
import pytest

from tests.web.conftest import SHEET
from web.funds import (Fund, FundSnapshot, FundsStore, SheetError, diff_snapshots, parse_sheet)


def _edited(edit) -> bytes:
    """Copy of the real sheet with `edit(worksheet)` applied."""
    wb = openpyxl.load_workbook(SHEET)
    edit(wb["Index Returns"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parses_real_sheet(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    assert snap.as_of == "31 Oct 2026"
    assert len(snap.indices) == 130
    n50 = snap.indices["NIFTY 50"]
    assert n50.etfs[0] == Fund(1, "SBI Nifty 50 ETF", 203017.0)
    assert n50.index_funds[2] == Fund(3, "Navi Nifty 50 Index Fund", 4055.0)
    assert snap.warnings == []
    assert snap.fund_count() == 315
    proxies = [v for v in snap.indices.values() if v.proxy_note]
    assert proxies and all(p.proxy_note.startswith("Proxy:") for p in proxies)


def test_empty_fund_cell_is_empty_list(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    microcap = next(ix for ix, i in ((u.id, u) for u in universe) if i.display_name == "Nifty Microcap 250")
    assert snap.indices[microcap].etfs == ()


def test_unknown_index(universe):
    data = _edited(lambda ws: ws.__setitem__("B5", "Nifty Bnak"))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert any("Row 5" in m and "Nifty Bnak" in m for m in e.value.errors)


def test_bad_fund_line(universe):
    data = _edited(lambda ws: ws.__setitem__("C5", "1. SBI Nifty 50 ETF 203017"))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert any(m.startswith("Row 5, Largest ETFs") for m in e.value.errors)


def test_duplicate_index(universe):
    data = _edited(lambda ws: ws.__setitem__("B6", "Nifty 50"))
    with pytest.raises(SheetError, match="twice"):
        parse_sheet(data, universe)


def test_missing_header(universe):
    data = _edited(lambda ws: ws.__setitem__("C4", "ETFs"))
    with pytest.raises(SheetError, match="Header row not found"):
        parse_sheet(data, universe)


def test_missing_tab(universe):
    def rename(ws):
        ws.title = "Other"
    with pytest.raises(SheetError, match="No tab named"):
        parse_sheet(_edited(rename), universe)


def test_not_xlsx_and_too_large(universe):
    with pytest.raises(SheetError, match="Not an .xlsx"):
        parse_sheet(b"hello", universe)
    with pytest.raises(SheetError, match="5 MB"):
        parse_sheet(b"PK\x03\x04" + b"0" * (5 * 1024 * 1024), universe)
    with pytest.raises(SheetError, match="Could not open"):
        parse_sheet(b"PK\x03\x04garbage", universe)


def test_missing_rows_warn(universe):
    snap = parse_sheet(_edited(lambda ws: ws.delete_rows(6)), universe)
    assert len(snap.indices) == 129
    assert snap.warnings and "1 indices not in the sheet" in snap.warnings[0]


def test_payload_round_trip(universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    back = FundSnapshot.from_payload(snap.to_payload())
    assert back.as_of == snap.as_of and back.indices == snap.indices


def test_store_save_rollback(db, universe):
    store = FundsStore(db)
    assert store.current() is None and not store.has_previous() and not store.rollback()
    a = parse_sheet(SHEET.read_bytes(), universe)
    store.save(a, "alice")
    assert store.current().as_of == "31 Oct 2026" and not store.has_previous()
    b = FundSnapshot("30 Nov 2026", dict(a.indices), [])
    store.save(b, "alice")
    assert store.current().as_of == "30 Nov 2026" and store.has_previous()
    c = FundSnapshot("31 Dec 2026", dict(a.indices), [])
    store.save(c, "alice")
    assert db.query_one("SELECT COUNT(*) AS n FROM fund_snapshots")["n"] == 2   # keeps 2
    assert store.rollback()
    assert store.current().as_of == "30 Nov 2026" and not store.has_previous()
    assert FundsStore(db).current().as_of == "30 Nov 2026"   # persisted


def test_seed_if_empty(db, universe, tmp_path):
    store = FundsStore(db)
    assert not store.seed_if_empty(tmp_path / "missing.xlsx", universe)
    assert store.seed_if_empty(SHEET, universe)
    assert not store.seed_if_empty(SHEET, universe)  # already has data


def test_diff(universe):
    a = parse_sheet(SHEET.read_bytes(), universe)
    assert diff_snapshots(None, a) == ["First upload"]
    changed = dict(a.indices)
    del changed["NIFTY 50"]
    b = FundSnapshot("30 Nov 2026", changed, [])
    d = diff_snapshots(a, b)
    assert "Data date: 31 Oct 2026 → 30 Nov 2026" in d
    assert "1 indices removed" in d
