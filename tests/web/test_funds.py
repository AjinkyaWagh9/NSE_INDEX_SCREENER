import io
import time
import zipfile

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
    assert snap.as_of == "30 Nov 2026"
    assert len(snap.indices) == 130
    n50 = snap.indices["NIFTY 50"]
    assert n50.etfs[0] == Fund(1, "SBI Nifty 50 ETF", 203017.0)
    assert n50.index_funds[2] == Fund(3, "Navi Nifty 50 Index Fund", 4055.0)
    assert n50.tri_returns["1M"] == pytest.approx(0.1348)
    assert n50.tri_returns["5Y"] == pytest.approx(0.1029)
    # 6M / 2Y are chained from the AUG2026 and NOV2025 dashboards.
    assert n50.tri_returns["6M"] == pytest.approx((1 + 0.0872) * (1 + 0.0289) - 1)
    assert n50.tri_returns["2Y"] == pytest.approx(((1 + 0.0082) * (1 + 0.0994)) ** 0.5 - 1)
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
    assert store.current().as_of == "30 Nov 2026" and not store.has_previous()
    b = FundSnapshot("31 Dec 2026", dict(a.indices), [])
    store.save(b, "alice")
    assert store.current().as_of == "31 Dec 2026" and store.has_previous()
    c = FundSnapshot("31 Jan 2027", dict(a.indices), [])
    store.save(c, "alice")
    assert db.query_one("SELECT COUNT(*) AS n FROM fund_snapshots")["n"] == 2   # keeps 2
    assert store.rollback()
    assert store.current().as_of == "31 Dec 2026" and not store.has_previous()
    assert FundsStore(db).current().as_of == "31 Dec 2026"   # persisted


def test_seed_if_empty(db, universe, tmp_path):
    store = FundsStore(db)
    assert not store.seed_if_empty(tmp_path / "missing.xlsx", universe)
    assert store.seed_if_empty(SHEET, universe)
    assert not store.seed_if_empty(SHEET, universe)  # already has data with TRI


def test_seed_upgrades_legacy_seed_without_tri(db, universe):
    snap = parse_sheet(SHEET.read_bytes(), universe)
    legacy = FundSnapshot("31 Oct 2026", {
        ix: type(v)(v.etfs, v.index_funds, v.proxy_note, {})
        for ix, v in snap.indices.items()
    }, [])
    store = FundsStore(db)
    store.save(legacy, "seed")
    assert store.seed_if_empty(SHEET, universe)
    assert store.current().as_of == "30 Nov 2026"
    assert store.current().indices["NIFTY 50"].tri_returns["1M"] == pytest.approx(0.1348)


def test_diff(universe):
    a = parse_sheet(SHEET.read_bytes(), universe)
    assert diff_snapshots(None, a) == ["First upload"]
    changed = dict(a.indices)
    del changed["NIFTY 50"]
    b = FundSnapshot("31 Dec 2026", changed, [])
    d = diff_snapshots(a, b)
    assert "Data date: 30 Nov 2026 → 31 Dec 2026" in d
    assert "1 indices removed" in d


def test_legacy_payload_without_tri_loads_cleanly():
    legacy = {
        "as_of": "31 Oct 2026",
        "indices": {
            "NIFTY 50": {
                "etfs": [{"rank": 1, "name": "SBI Nifty 50 ETF", "aum_cr": 100.0}],
                "index_funds": [],
                "proxy_note": None,
            }
        },
    }
    snap = FundSnapshot.from_payload(legacy)
    assert snap.indices["NIFTY 50"].tri_returns == {}


def test_bad_tri_cell_is_rejected(universe):
    data = _edited(lambda ws: ws.__setitem__("E5", "not-a-number"))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert any("Row 5, 1M" in m for m in e.value.errors)


def test_too_many_rows(universe):
    def edit(ws):
        for i in range(2001):
            ws.cell(row=200 + i, column=2, value=f"Filler {i}")
    with pytest.raises(SheetError) as e:
        parse_sheet(_edited(edit), universe)
    assert e.value.errors == ["Sheet has more than 2000 rows"]


def test_unzipped_size_limit(universe, monkeypatch):
    import web.funds as funds
    monkeypatch.setattr(funds, "MAX_UNZIPPED_BYTES", 1000)
    with pytest.raises(SheetError) as e:
        parse_sheet(SHEET.read_bytes(), universe)
    assert e.value.errors == ["File is too large once unzipped"]


def test_corrupt_worksheet_part_is_sheet_error(universe):
    src = zipfile.ZipFile(io.BytesIO(SHEET.read_bytes()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for item in src.infolist():
            blob = src.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                blob = blob[: len(blob) // 3] + b"\x00garbage<<<"
            out.writestr(item, blob)
    with pytest.raises(SheetError):
        parse_sheet(buf.getvalue(), universe)


def test_long_fund_line_rejected_fast(universe):
    data = _edited(lambda ws: ws.__setitem__("C5", "1. X" + " " * 20000 + "(₹1 cr"))
    t0 = time.perf_counter()
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert time.perf_counter() - t0 < 1
    assert any(m.startswith("Row 5, Largest ETFs") for m in e.value.errors)


def test_long_index_name_and_as_of_truncated(universe):
    data = _edited(lambda ws: (ws.__setitem__("B5", "N" * 500), ws.__setitem__("L6", "D" * 500)))
    with pytest.raises(SheetError) as e:
        parse_sheet(data, universe)
    assert all(len(m) < 200 for m in e.value.errors)


def test_as_of_truncated(universe):
    data = _edited(lambda ws: ws.__setitem__("L5", "D" * 500))
    snap = parse_sheet(data, universe)
    assert len(snap.as_of) <= 40


def test_no_funds_warning(universe):
    def edit(ws):
        for r in range(5, ws.max_row + 1):
            ws.cell(row=r, column=3).value = None
            ws.cell(row=r, column=4).value = None
    snap = parse_sheet(_edited(edit), universe)
    assert snap.fund_count() == 0
    assert "No funds found in the sheet" in snap.warnings
