import asyncio

from screener.core.db import BarStore
from screener.core.service import ScreenerService
from web.broadcaster import CLOSE, Broadcaster
from web.rows import make_row_builder


class Rows:
    """Fake row builder: each build bumps a version so we can see rebuilt rows."""

    def __init__(self, ids):
        self.ids, self.version, self.calls = list(ids), 0, []

    def __call__(self, ids=None):
        self.version += 1
        self.calls.append(None if ids is None else sorted(ids))
        return [{"id": i, "v": self.version} for i in (self.ids if ids is None else sorted(ids))]


def make(ids=("A", "B", "C"), queue_size=8):
    rows = Rows(ids)
    b = Broadcaster(rows, queue_size=queue_size, now_str=lambda: "10:00:00", clock=lambda: 123.0)
    b.start(None)
    return b, rows


def drain(client):
    out = []
    while not client.queue.empty():
        out.append(client.queue.get_nowait())
    return out


def test_start_builds_snapshot():
    b, rows = make()
    assert [r["id"] for r in b.snapshot()] == ["A", "B", "C"]
    assert rows.calls == [None]


def test_flush_nothing_pending():
    b, _ = make()
    c = b.register()
    assert b.flush() is False
    assert drain(c) == []


def test_coalesces_changes_into_one_message():
    b, rows = make()
    c1, c2 = b.register(), b.register()
    b.mark_changed(["A"])
    b.mark_changed(["B", "A"])
    assert b.flush() is True
    for c in (c1, c2):
        (msg,) = drain(c)
        assert msg["type"] == "quotes" and msg["updated_at"] == "10:00:00" and msg["ts"] == 123.0
        assert [r["id"] for r in msg["rows"]] == ["A", "B"]
    assert rows.calls[-1] == ["A", "B"]
    snap = {r["id"]: r["v"] for r in b.snapshot()}
    assert snap["A"] == snap["B"] == 2 and snap["C"] == 1


def test_mark_all_rebuilds_everything():
    b, rows = make()
    c = b.register()
    b.mark_changed(["A"])
    b.mark_all()
    b.flush()
    (msg,) = drain(c)
    assert len(msg["rows"]) == 3 and rows.calls[-1] is None


def test_slow_client_dropped():
    b, _ = make(queue_size=2)
    slow, fast = b.register(), b.register()
    for _ in range(3):
        b.mark_changed(["A"])
        b.flush()
        drain(fast)
    assert slow.dropped and b.client_count == 1
    assert drain(slow) == [CLOSE]


def test_status_without_loop_and_with_loop():
    b, _ = make()
    assert b.status["state"] == "offline"
    b.publish_status("live", "Live")
    assert b.status == {"type": "status", "state": "live", "message": "Live", "updated_at": "—"}

    async def scenario():
        b2 = Broadcaster(Rows(["A"]), now_str=lambda: "x")
        b2.start(asyncio.get_running_loop())
        c = b2.register()
        b2.publish_status("busy", "Connecting")
        await asyncio.sleep(0)
        return drain(c)
    msgs = asyncio.run(scenario())
    assert msgs[0]["type"] == "status" and msgs[0]["state"] == "busy"


def test_unregister():
    b, _ = make()
    c = b.register()
    b.unregister(c)
    b.unregister(c)  # idempotent
    assert b.client_count == 0


def test_public_rows_hide_funds(universe, tmp_path):
    service = ScreenerService(universe, BarStore(tmp_path / "bars.db"))
    rows = make_row_builder(service)(None)
    assert len(rows) == 130
    assert all("etfs" not in r and "index_funds" not in r for r in rows)
    amfi = [i for i in universe if i.source == "amfi"]
    by_id = {r["id"]: r for r in rows}
    for info in amfi:
        assert by_id[info.id]["note"].startswith("Tracking-fund NAV")
        assert info.nav_fund_name not in by_id[info.id]["note"]
    one = make_row_builder(service)(["NIFTY 50"])
    assert [r["id"] for r in one] == ["NIFTY 50"]
