"""Open many viewer WebSockets against a running app and report update delay.

    ulimit -n 4096
    FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000 --ws-max-size 4096   # other shell
    python3 tools/ws_load.py --url ws://localhost:8000/ws --clients 1000 --seconds 60

Pass criteria (spec): p95 delay < 1.0 s, no clients dropped. Watch CPU/RSS with `top` or `docker stats`.
Delay is measured against the server's `ts`, so run on the same host as the server or with synced clocks.
"""
import math
import argparse
import asyncio
import json
import statistics
import time

import websockets


async def viewer(idx: int, url: str, stats: dict, stop: asyncio.Event, origin=None) -> None:
    try:
        async with websockets.connect(url, open_timeout=30, max_size=2 ** 22, origin=origin) as ws:
            stats["connected"] += 1
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1)
                except asyncio.TimeoutError:
                    continue
                msg = json.loads(raw)
                if msg.get("type") == "quotes" and "ts" in msg:
                    stats["delays"].append(time.time() - msg["ts"])
                    stats["per_client"][idx] += 1
    except websockets.ConnectionClosed as e:
        stats["closed"] += 1
        rcvd = getattr(e, "rcvd", None)
        if getattr(rcvd, "code", None) == 1013:
            stats["dropped_slow"] += 1
    except Exception:  # noqa: BLE001
        stats["failed"] += 1


async def main(url: str, clients: int, seconds: float, ramp: float, origin=None) -> int:
    stats = {"connected": 0, "closed": 0, "dropped_slow": 0, "failed": 0, "delays": [],
             "per_client": [0] * clients}
    stop = asyncio.Event()
    tasks = []
    for i in range(clients):
        tasks.append(asyncio.create_task(viewer(i, url, stats, stop, origin)))
        await asyncio.sleep(ramp / clients)
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    d = sorted(stats["delays"])
    p50 = statistics.median(d) if d else float("nan")
    p95 = d[max(math.ceil(0.95 * len(d)) - 1, 0)] if d else float("nan")
    silent = sum(1 for c in stats["per_client"] if c == 0)
    print(f"clients={clients} connected={stats['connected']} failed={stats['failed']} "
          f"closed={stats['closed']} dropped_slow={stats['dropped_slow']} silent={silent}")
    print(f"messages={len(d)} delay p50={p50:.3f}s p95={p95:.3f}s max={(d[-1] if d else float('nan')):.3f}s")
    problems = []
    if stats["connected"] != clients:
        problems.append(f"connected {stats['connected']} != {clients}")
    if stats["failed"]:
        problems.append(f"failed={stats['failed']}")
    if stats["closed"]:
        problems.append(f"closed={stats['closed']} (server closed early)")
    if stats["dropped_slow"]:
        problems.append(f"dropped_slow={stats['dropped_slow']}")
    if silent:
        problems.append(f"{silent} clients received no quotes message")
    if not d or not p95 < 1.0:
        problems.append(f"p95 {p95:.3f}s not < 1.0s")
    for p in problems:
        print("FAILED CRITERION:", p)
    print("FAIL" if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8000/ws")
    ap.add_argument("--clients", type=int, default=1000)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--ramp", type=float, default=20, help="seconds to open all clients")
    ap.add_argument("--origin", help="Origin header; required against ENV=prod (e.g. https://indices.example.com)")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.url, a.clients, a.seconds, a.ramp, a.origin)))
