import csv
import io
from datetime import date

import openpyxl
import pytest
from fastapi.testclient import TestClient

from tests.web.test_api import build
from web.export import export_returns, filter_pri_rows, filter_tri_rows, render_csv, render_xlsx, sort_rows


@pytest.fixture
def client(tmp_path):
    app, _ = build(tmp_path)
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def _sample_pri():
    return [
        {
            "id": "NIFTY 50",
            "name": "Nifty 50",
            "tab": "equity",
            "category": "Broad Market",
            "source": "kite",
            "as_of": "2026-12-03",
            "returns": {"gap": 0.001, "day": -0.005, "7D": 0.01, "15D": None, "1M": 0.02, "1Y": 0.15},
        },
        {
            "id": "NIFTY BANK",
            "name": "Nifty Bank",
            "tab": "equity",
            "category": "Sector",
            "source": "kite",
            "as_of": "2026-12-03",
            "returns": {"gap": 0.0, "day": 0.012, "7D": 0.03, "15D": 0.04, "1M": 0.05, "1Y": 0.22},
        },
        {
            "id": "GSEC10YR",
            "name": "Nifty 10 yr Benchmark G-Sec",
            "tab": "debt",
            "category": "Debt",
            "source": "amfi",
            "as_of": "2026-12-02",
            "returns": {"gap": None, "day": 0.0002, "7D": 0.001, "15D": 0.002, "1M": 0.005, "1Y": 0.075},
        },
    ]


def test_filter_and_sort_helpers():
    rows = _sample_pri()
    assert [r["id"] for r in filter_pri_rows(rows, tab="All")] == ["NIFTY 50", "NIFTY BANK"]
    assert [r["id"] for r in filter_pri_rows(rows, tab="Debt")] == ["GSEC10YR"]
    assert [r["id"] for r in filter_pri_rows(rows, tab="Sector")] == ["NIFTY BANK"]
    assert [r["id"] for r in filter_pri_rows(rows, tab="All", q="bank")] == ["NIFTY BANK"]

    sorted_desc = sort_rows(rows, col="15D", asc=False)
    assert [r["id"] for r in sorted_desc] == ["NIFTY BANK", "GSEC10YR", "NIFTY 50"]
    sorted_asc = sort_rows(rows, col="15D", asc=True)
    assert [r["id"] for r in sorted_asc] == ["GSEC10YR", "NIFTY BANK", "NIFTY 50"]

    tri_rows = [
        {"id": "A", "name": "Alpha", "tab": "equity", "category": "Sector", "returns": {"1Y": 0.1}},
        {"id": "B", "name": "Beta", "tab": "debt", "category": "Debt", "returns": {"1Y": 0.06}},
    ]
    assert [r["id"] for r in filter_tri_rows(tri_rows, "All Categories")] == ["A", "B"]
    assert [r["id"] for r in filter_tri_rows(tri_rows, "Equity (All)")] == ["A"]
    assert [r["id"] for r in filter_tri_rows(tri_rows, "Debt")] == ["B"]
    assert [r["id"] for r in filter_tri_rows(tri_rows, "Sector")] == ["A"]


def test_render_csv_formatting_and_formula_guard():
    rows = [
        {
            "id": "TEST",
            "name": "=CMD()",
            "tab": "equity",
            "category": "Broad Market",
            "source": "kite",
            "as_of": "2026-12-03",
            "returns": {"gap": 0.00001, "day": -0.025, "1Y": None},
        }
    ]
    raw = render_csv(rows, ["gap", "day", "1Y"], {"gap": "Gap %", "day": "Day %", "1Y": "1Y"}, "pri")
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    parsed = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert parsed[0] == ["Category", "Index", "Gap %", "Day %", "1Y", "Source", "As Of"]
    assert parsed[1] == ["Broad Market", "'=CMD()", "0.00%", "-2.50%", "", "Kite PRI", "2026-12-03"]


def test_render_xlsx_formatting_and_sheets():
    rows = _sample_pri()[:2]
    raw = render_xlsx([
        ("PRI: Equity / All [Live] Extra Long Sheet Name", rows, ["gap", "1Y"], {"gap": "Gap %", "1Y": "1Y"}, "pri", None),
    ])
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    assert len(wb.sheetnames) == 1
    assert len(wb.sheetnames[0]) <= 31
    ws = wb.active
    assert ws.freeze_panes == "A2"
    assert [ws.cell(1, c).value for c in range(1, 7)] == ["Category", "Index", "Gap %", "1Y", "Source", "As Of"]
    assert ws.cell(2, 2).value == "Nifty 50"
    assert ws.cell(2, 4).value == pytest.approx(0.15)
    assert ws.cell(2, 4).number_format == "0.00%"


def test_export_returns_invalid_inputs():
    with pytest.raises(ValueError):
        export_returns([], {}, fmt="pdf")
    with pytest.raises(ValueError):
        export_returns([], {}, mode="unknown")


def test_api_export_csv_pri(client):
    r = client.get("/api/export", params={"format": "csv", "mode": "pri", "tab": "All"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment;" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.csv"')
    assert r.headers["cache-control"] == "no-store"

    text = r.content.decode("utf-8-sig")
    assert "SBI Nifty 50 ETF" not in text
    assert "203017" not in text

    parsed = list(csv.reader(io.StringIO(text)))
    assert parsed[0][:4] == ["Category", "Index", "Gap %", "Day %"]
    assert parsed[0][-2:] == ["Source", "As Of"]
    assert len(parsed) > 50
    assert all(row[0] != "Debt" for row in parsed[1:])


def test_api_export_xlsx_tri_and_filtered(client):
    r = client.get("/api/export", params={
        "format": "xlsx",
        "mode": "tri",
        "tri_category": "Equity (All)",
        "q": "nifty 50",
        "sort": "1M",
        "asc": "false",
    })
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert r.headers["content-disposition"].endswith('.xlsx"')

    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    ws = wb.active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert headers[:3] == ["Category", "Index", "1M"]
    assert headers[-2:] == ["Source", "As Of"]
    names = [ws.cell(row, 2).value for row in range(2, ws.max_row + 1)]
    assert "Nifty 50" in names
    assert all("nifty 50" in n.lower() for n in names)
    n50_row = next(row for row in range(2, ws.max_row + 1) if ws.cell(row, 2).value == "Nifty 50")
    assert ws.cell(n50_row, 3).value == pytest.approx(0.1348)
    assert ws.cell(n50_row, headers.index("As Of") + 1).value == "30 Nov 2026"


def test_api_export_xlsx_all_tabs(client):
    r = client.get("/api/export", params={"format": "xlsx", "mode": "all"})
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["PRI - Equity", "PRI - Debt", "Monthly TRI"]
    assert wb["PRI - Equity"].max_row > 50
    assert wb["PRI - Debt"].max_row > 2
    assert wb["Monthly TRI"].max_row > 50


def test_api_export_rejects_bad_params(client):
    assert client.get("/api/export", params={"format": "pdf"}).status_code == 400
    assert client.get("/api/export", params={"mode": "bogus"}).status_code == 400
