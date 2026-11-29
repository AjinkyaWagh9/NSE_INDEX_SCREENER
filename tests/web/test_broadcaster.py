import asyncio
import threading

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


class FlakyRows(Rows):
    """Raises on the first build after start()."""

    def __init__(self, ids):
        super().__init__(ids)
        self.fail = False

    def __call__(self, ids=None):
        if self.fail:
            self.fail = False
            raise RuntimeError("boom")
        return super().__call__(ids)


def test_failed_build_keeps_changed_ids():
    rows = FlakyRows(["A", "B", "C"])
    b = Broadcaster(rows, now_str=lambda: "t")
    b.start(None)
    c = b.register()
    b.mark_changed(["A", "B"])
    rows.fail = True
    try:
        b.flush()
        raise AssertionError("expected failure")
    except RuntimeError:
        pass
    assert drain(c) == []
    assert b.flush() is True
    (msg,) = drain(c)
    assert [r["id"] for r in msg["rows"]] == ["A", "B"]


def test_failed_build_keeps_full_flag():
    rows = FlakyRows(["A", "B", "C"])
    b = Broadcaster(rows, now_str=lambda: "t")
    b.start(None)
    c = b.register()
    b.mark_all()
    rows.fail = True
    try:
        b.flush()
        raise AssertionError("expected failure")
    except RuntimeError:
        pass
    assert b.flush() is True
    (msg,) = drain(c)
    assert len(msg["rows"]) == 3 and rows.calls[-1] is None


def test_concurrent_mark_changed_loses_nothing():
    universe = [f"S{i}" for i in range(4000)]
    b = Broadcaster(Rows(universe), now_str=lambda: "t", queue_size=100000)
    b.start(None)
    c = b.register()

    def work(n):
        for i in range(n * 500, (n + 1) * 500):
            b.mark_changed([universe[i]])

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        b.flush()
    for t in threads:
        t.join()
    b.flush()
    seen = {r["id"] for m in drain(c) for r in m["rows"]}
    assert seen == set(universe)


def test_publish_status_from_other_thread():
    async def scenario():
        b = Broadcaster(Rows(["A"]), now_str=lambda: "x")
        b.start(asyncio.get_running_loop())
        c = b.register()
        t = threading.Thread(target=b.publish_status, args=("live", "Live"))
        t.start()
        t.join()
        await asyncio.sleep(0.05)
        return drain(c)
    msgs = asyncio.run(scenario())
    assert len(msgs) == 1 and msgs[0]["type"] == "status" and msgs[0]["state"] == "live"


PUBLIC_KEYS = {"id", "name", "tab", "category", "source", "as_of", "live", "latest", "note", "returns"}


def test_public_rows_hide_funds(universe, tmp_path):
    store = BarStore(tmp_path / "bars.db")
    try:
        service = ScreenerService(universe, store)
        rows = make_row_builder(service)(None)
        assert len(rows) == 130
        assert all(set(r) == PUBLIC_KEYS for r in rows)
        amfi = [i for i in universe if i.source == "amfi"]
        by_id = {r["id"]: r for r in rows}
        for info in amfi:
            assert by_id[info.id]["note"].startswith("Tracking-fund NAV")
            assert info.nav_fund_name not in by_id[info.id]["note"]
        one = make_row_builder(service)(["NIFTY 50"])
        assert [r["id"] for r in one] == ["NIFTY 50"]
    finally:
        store.close()
