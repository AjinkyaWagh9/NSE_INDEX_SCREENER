"""Export index returns (PRI and monthly TRI) as CSV or Excel (.xlsx)."""
import csv
import io
import math
import re
from datetime import date
from typing import Optional, Sequence

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from screener.core.returns import PERIODS

PRI_VALUE_COLS = ("gap", "day", *PERIODS)
PRI_COL_LABELS = {"gap": "Gap %", "day": "Day %", **{p: p for p in PERIODS}}
_SHEET_BAD_CHARS = re.compile(r"[:\\/?*\[\]]")
_SLUG_BAD_CHARS = re.compile(r"[^a-z0-9]+")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_HEADER_FONT = Font(bold=True, color="0F172A")
_HEADER_FILL = PatternFill("solid", fgColor="E2E8F0")
_HEADER_BORDER = Border(bottom=Side(style="thin", color="94A3B8"))
_LEFT = Alignment(horizontal="left", vertical="center")
_RIGHT = Alignment(horizontal="right", vertical="center")


def filter_pri_rows(rows: list[dict], tab: str = "All", q: str = "") -> list[dict]:
    """Filter PRI rows using the same tab and search rules as the web UI."""
    query = (q or "").strip().lower()
    out = []
    for r in rows:
        if tab == "All":
            if r.get("tab") != "equity":
                continue
        elif tab == "Debt":
            if r.get("tab") != "debt":
                continue
        elif r.get("category") != tab:
            continue
        if query and not _matches_query(r, query):
            continue
        out.append(r)
    return out


def filter_tri_rows(rows: list[dict], tri_category: str = "All Categories", q: str = "") -> list[dict]:
    """Filter Monthly TRI rows using the same category and search rules as the web UI."""
    query = (q or "").strip().lower()
    out = []
    for r in rows:
        if tri_category == "Equity (All)":
            if r.get("tab") != "equity":
                continue
        elif tri_category == "Debt":
            if r.get("tab") != "debt":
                continue
        elif tri_category != "All Categories" and r.get("category") != tri_category:
            continue
        if query and not _matches_query(r, query):
            continue
        out.append(r)
    return out


def _matches_query(row: dict, query: str) -> bool:
    return (
        query in str(row.get("name") or "").lower()
        or query in str(row.get("id") or "").lower()
        or query in str(row.get("category") or "").lower()
    )


def sort_rows(rows: list[dict], col: str = "1Y", asc: bool = False) -> list[dict]:
    """Sort rows by column with missing values always placed last."""
    present = []
    missing = []
    for r in rows:
        if col == "category":
            val = r.get("category")
        elif col == "name":
            val = r.get("name")
        else:
            val = (r.get("returns") or {}).get(col)
        if val is None or (isinstance(val, float) and not math.isfinite(val)):
            missing.append(r)
        else:
            present.append((val, r))

    if col in ("category", "name"):
        present.sort(key=lambda item: (str(item[0]).casefold(), str(item[0])), reverse=not asc)
    else:
        present.sort(key=lambda item: float(item[0]), reverse=not asc)
    return [r for _, r in present] + missing


def _source_label(row: dict, mode: str) -> str:
    if mode == "tri":
        return "Tracking-fund NAV (proxy)" if row.get("is_proxy") else "NSE Index Dashboard (TRI)"
    src = row.get("source")
    if src == "amfi":
        return "Tracking-fund NAV"
    if src == "kite":
        return "Kite PRI"
    return str(src or "")


def _build_table(
    rows: list[dict],
    value_cols: Sequence[str],
    col_labels: dict[str, str],
    mode: str,
    tri_as_of: Optional[str] = None,
) -> tuple[list[str], list[list], int, int]:
    headers = ["Category", "Index", *(col_labels.get(c, c) for c in value_cols), "Source", "As Of"]
    pct_start = 2
    pct_end = pct_start + len(value_cols)
    data_rows = []
    for r in rows:
        returns = r.get("returns") or {}
        as_of = (tri_as_of or "") if mode == "tri" else (r.get("as_of") or "")
        data_rows.append([
            r.get("category") or "",
            r.get("name") or "",
            *(returns.get(c) for c in value_cols),
            _source_label(r, mode),
            as_of,
        ])
    return headers, data_rows, pct_start, pct_end


def _fmt_csv_pct(val: Optional[float]) -> str:
    if val is None or not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val):
        return ""
    if abs(val) < 0.00005:
        return "0.00%"
    return f"{val * 100:.2f}%"


def _safe_csv_text(val: object) -> str:
    s = "" if val is None else str(val)
    return f"'{s}" if s.startswith(_FORMULA_PREFIXES) else s


def render_csv(
    rows: list[dict],
    value_cols: Sequence[str],
    col_labels: dict[str, str],
    mode: str,
    tri_as_of: Optional[str] = None,
) -> bytes:
    """Serialize rows into UTF-8 with BOM CSV bytes suitable for Excel and Sheets."""
    headers, data_rows, pct_start, pct_end = _build_table(rows, value_cols, col_labels, mode, tri_as_of)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(headers)
    for row in data_rows:
        out_row = []
        for idx, val in enumerate(row):
            if pct_start <= idx < pct_end:
                out_row.append(_fmt_csv_pct(val))
            else:
                out_row.append(_safe_csv_text(val))
        writer.writerow(out_row)
    return buf.getvalue().encode("utf-8-sig")


def _safe_sheet_title(title: str) -> str:
    cleaned = _SHEET_BAD_CHARS.sub("-", title).strip()
    return (cleaned or "Returns")[:31]


def _write_sheet(
    ws,
    title: str,
    headers: list[str],
    data_rows: list[list],
    pct_start: int,
    pct_end: int,
) -> None:
    ws.title = _safe_sheet_title(title)
    widths = [len(str(h)) for h in headers]

    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=h)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _HEADER_BORDER
        cell.alignment = _RIGHT if pct_start <= (col_idx - 1) < pct_end else _LEFT

    for row_idx, row in enumerate(data_rows, start=2):
        for col_idx, val in enumerate(row, start=1):
            idx0 = col_idx - 1
            if pct_start <= idx0 < pct_end:
                num = float(val) if (
                    val is not None and isinstance(val, (int, float))
                    and not isinstance(val, bool) and math.isfinite(val)
                ) else None
                cell = ws.cell(row=row_idx, column=col_idx, value=num)
                cell.number_format = "0.00%"
                cell.alignment = _RIGHT
                if num is not None:
                    widths[idx0] = max(widths[idx0], len(f"{num * 100:.2f}%"))
            else:
                text = "" if val is None else str(val)
                cell = ws.cell(row=row_idx, column=col_idx, value=text)
                cell.alignment = _LEFT
                widths[idx0] = max(widths[idx0], len(text))

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    last_row = max(1, len(data_rows) + 1)
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    for col_idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = min(44, max(10, w + 3))


def render_xlsx(sheets: list[tuple[str, list[dict], Sequence[str], dict[str, str], str, Optional[str]]]) -> bytes:
    """Build an .xlsx workbook from one or more (sheet_title, rows, value_cols, col_labels, mode, tri_as_of)."""
    wb = openpyxl.Workbook()
    for i, (title, rows, value_cols, col_labels, mode, tri_as_of) in enumerate(sheets):
        ws = wb.active if i == 0 else wb.create_sheet()
        headers, data_rows, pct_start, pct_end = _build_table(rows, value_cols, col_labels, mode, tri_as_of)
        _write_sheet(ws, title, headers, data_rows, pct_start, pct_end)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _slug(value: str, fallback: str) -> str:
    s = _SLUG_BAD_CHARS.sub("-", (value or "").lower()).strip("-")
    return s or fallback


def build_filename(
    mode: str,
    fmt: str,
    tab: str = "All",
    tri_category: str = "All Categories",
    as_date: Optional[date] = None,
) -> str:
    """Return a clean ASCII download filename."""
    day = (as_date or date.today()).isoformat()
    if mode == "all":
        stem = f"nse-index-returns-all-{day}"
    elif mode == "tri":
        stem = f"nse-index-returns-tri-{_slug(tri_category, 'all')}-{day}"
    else:
        stem = f"nse-index-returns-pri-{_slug(tab, 'all')}-{day}"
    return f"{stem}.{fmt}"


def export_returns(
    pri_rows: list[dict],
    tri_payload: dict,
    *,
    fmt: str = "csv",
    mode: str = "pri",
    tab: str = "All",
    tri_category: str = "All Categories",
    q: str = "",
    sort: str = "1Y",
    asc: bool = False,
    as_date: Optional[date] = None,
) -> tuple[bytes, str, str]:
    """Produce (body_bytes, media_type, filename) for /api/export."""
    fmt_norm = (fmt or "").lower()
    if fmt_norm not in ("csv", "xlsx"):
        raise ValueError(f"Unsupported format: {fmt}")
    mode_norm = (mode or "").lower()
    if mode_norm not in ("pri", "tri", "all"):
        raise ValueError(f"Unsupported mode: {mode}")

    tri_periods = list(tri_payload.get("periods") or ())
    tri_labels = {p: p for p in tri_periods}
    tri_rows = list(tri_payload.get("rows") or ())
    tri_as_of = tri_payload.get("as_of")

    if mode_norm == "all":
        equity_rows = sort_rows(filter_pri_rows(pri_rows, tab="All", q=q), col=sort, asc=asc)
        debt_rows = sort_rows(filter_pri_rows(pri_rows, tab="Debt", q=q), col=sort, asc=asc)
        if fmt_norm == "csv":
            combined = equity_rows + debt_rows
            body = render_csv(combined, PRI_VALUE_COLS, PRI_COL_LABELS, "pri")
        else:
            tri_sort = sort if sort in ("category", "name", *tri_periods) else "1Y"
            tri_all = sort_rows(filter_tri_rows(tri_rows, tri_category="All Categories", q=q), col=tri_sort, asc=asc)
            sheets = [
                ("PRI - Equity", equity_rows, PRI_VALUE_COLS, PRI_COL_LABELS, "pri", None),
                ("PRI - Debt", debt_rows, PRI_VALUE_COLS, PRI_COL_LABELS, "pri", None),
                ("Monthly TRI", tri_all, tri_periods, tri_labels, "tri", tri_as_of),
            ]
            body = render_xlsx(sheets)
    elif mode_norm == "tri":
        filtered = sort_rows(filter_tri_rows(tri_rows, tri_category=tri_category, q=q), col=sort, asc=asc)
        if fmt_norm == "csv":
            body = render_csv(filtered, tri_periods, tri_labels, "tri", tri_as_of)
        else:
            title = "Monthly TRI" if tri_category == "All Categories" else f"TRI - {tri_category}"
            body = render_xlsx([(title, filtered, tri_periods, tri_labels, "tri", tri_as_of)])
    else:
        filtered = sort_rows(filter_pri_rows(pri_rows, tab=tab, q=q), col=sort, asc=asc)
        if fmt_norm == "csv":
            body = render_csv(filtered, PRI_VALUE_COLS, PRI_COL_LABELS, "pri")
        else:
            title = f"PRI - {tab}"
            body = render_xlsx([(title, filtered, PRI_VALUE_COLS, PRI_COL_LABELS, "pri", None)])

    media = (
        "text/csv; charset=utf-8"
        if fmt_norm == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    filename = build_filename(mode_norm, fmt_norm, tab=tab, tri_category=tri_category, as_date=as_date)
    return body, media, filename
