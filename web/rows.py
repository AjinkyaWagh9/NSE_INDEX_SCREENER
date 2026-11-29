"""Row dictionaries sent to the public page: returns only, no fund data."""
from typing import Callable, Iterable, Optional

from screener.core.config import today_ist
from screener.core.service import RowData

_FUND_KEYS = ("etfs", "index_funds")


def public_row(row: RowData) -> dict:
    d = row.to_dict()
    for key in _FUND_KEYS:
        d.pop(key, None)
    if d.get("source") == "amfi":
        when = row.result.as_of.strftime(" · %d %b %Y") if row.result.as_of else ""
        d["note"] = f"Tracking-fund NAV{when}"
    return d


def make_row_builder(service, today: Callable = today_ist) -> Callable[[Optional[Iterable[str]]], list[dict]]:
    def build(ids: Optional[Iterable[str]] = None) -> list[dict]:
        day = today()
        targets = [i.id for i in service.universe] if ids is None else list(ids)
        return [public_row(service.row(ix, day)) for ix in targets]
    return build
