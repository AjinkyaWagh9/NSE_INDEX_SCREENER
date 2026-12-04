from datetime import date

import pytest
import requests

from web.valuation import (MAX_CSV_BYTES, ValuationError, ValuationSnapshot, ValuationStore, fetch_latest,
                           parse_csv)

HEADER = ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,"
          "Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n")


def csv_bytes(day="03-12-2026", extra=""):
    return (HEADER
            + f"Nifty 50,{day},25779.85,25820,25480.75,25648.5,-21.5,-.08,302933178,29974.91,20.89,3.15,1.33\n"
            + f"Nifty Healthcare Index,{day},1,1,1,1,0,0,0,0,35.10,5.20,.55\n"
            + f"Nifty 8-13 yr G-Sec,{day},1,1,1,1,0,0,-,-,-,-,-\n"
            + f"India VIX,{day},1,1,1,1,0,0,-,-,-,-,-\n" + extra).encode()


def test_parses_ratios_and_matches_index_names(universe):
    snap = parse_csv(b"\xef\xbb\xbf" + csv_bytes(), universe, "nse")   # BOM tolerated
    assert snap.as_of == date(2026, 12, 3) and snap.source == "nse"
    assert snap.values["NIFTY 50"] == {"pe": 20.89, "pb": 3.15, "dy": 1.33}
    hc = next(i.id for i in universe if "HEALTHCARE" in i.id and "MIDSMALL" not in i.id
              and "500" not in i.id)
    assert snap.values[hc]["pe"] == 35.10                # 'Nifty Healthcare Index' -> Nifty Healthcare
    assert snap.values[hc]["dy"] == 0.55
    assert all(v is not None for v in snap.values["NIFTY 50"].values())
    assert not any("G-SEC" in k for k in snap.values)  # rows with only '-' are skipped


def test_every_live_priced_index_matches_a_real_nse_file(universe):
    # Names as NSE spells them in ind_close_all (3 Dec 2026) for indices in the app.
    names = ["Nifty 50", "NIFTY Midcap 100", "Nifty Healthcare Index", "NIFTY100 Quality 30",
             "Nifty200 Alpha 30", "Nifty Capital Markets", "NIFTY LargeMidcap 250"]
    body = HEADER + "".join(f"{n},03-12-2026,1,1,1,1,0,0,0,0,20,3,1\n" for n in names)
    assert len(parse_csv(body.encode(), universe, "nse").values) == len(names)


@pytest.mark.parametrize("data,msg", [
    (b"a,b,c\n1,2,3\n", "missing columns"),
    (b"\xff\xfe\x00bad", "Not a CSV"),
    (HEADER.encode() + b"Something Else,03-12-2026,1,1,1,1,0,0,0,0,1,1,1\n", "No P/E or P/B"),
    (b"x" * (MAX_CSV_BYTES + 1), "larger than 1 MB"),
])
def test_rejects_wrong_files(universe, data, msg):
    with pytest.raises(ValuationError) as e:
        parse_csv(data, universe, "admin")
    assert msg in e.value.errors[0]


class Resp:
    def __init__(self, status, body=b""):
        self.status_code, self.content = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class Session:
    def __init__(self, by_date):
        self.by_date, self.urls = by_date, []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        return self.by_date.get(url.rsplit("_", 1)[1][:8], Resp(404))


def test_fetch_walks_back_over_weekend_and_missing_days(universe):
    # Monday 7 Dec 2026, file not out yet; Friday 4 Dec is the latest.
    sess = Session({"04122026": Resp(200, csv_bytes("04-12-2026"))})
    snap = fetch_latest(date(2026, 12, 7), universe, session=sess)
    assert snap.as_of == date(2026, 12, 4)
    assert [u.rsplit("_", 1)[1] for u in sess.urls] == ["07122026.csv", "04122026.csv"]  # no Sat/Sun


def test_fetch_html_block_page_is_an_error(universe):
    sess = Session({"04122026": Resp(200, b"<html>Access Denied</html>")})
    with pytest.raises(ValuationError):
        fetch_latest(date(2026, 12, 4), universe, session=sess)


def test_fetch_network_error_propagates(universe):
    class Down:
        def get(self, *a, **k):
            raise requests.ConnectionError("blocked")
    with pytest.raises(requests.ConnectionError):
        fetch_latest(date(2026, 12, 4), universe, session=Down())


def test_store_keeps_newest_and_survives_restart(db):
    store = ValuationStore(db)
    assert store.current() is None and store.for_index("NIFTY 50")["pe"] is None
    new = ValuationSnapshot(date(2026, 12, 4), "admin", {"NIFTY 50": {"pe": 21.0, "pb": 3.2, "dy": 1.3}})
    store.save(new)
    old = ValuationSnapshot(date(2026, 12, 3), "nse", {"NIFTY 50": {"pe": 20.0, "pb": 3.0, "dy": 1.0}})
    assert store.save_if_newer(old) is False                 # never overwrite newer data
    again = ValuationStore(db)
    assert again.for_index("NIFTY 50") == {"id": "NIFTY 50", "as_of": "04 Dec 2026",
                                           "pe": 21.0, "pb": 3.2, "dy": 1.3}
    assert again.status() == {"as_of": "04 Dec 2026", "source": "admin", "count": 1}
