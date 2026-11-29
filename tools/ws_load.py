"""Open many viewer WebSockets against a running app and report update delay.

    ulimit -n 4096
    FAKE_FEED=1 DATA_DIR=./.devdata python3 -m uvicorn web.server:app --port 8000   # other shell
    python3 tools/ws_load.py --url ws://localhost:8000/ws --clients 1000 --seconds 60

Pass criteria (spec): p95 delay < 1.0 s, no clients dropped. Watch CPU/RSS with `top` or `docker stats`.
"""
import argparse
import asyncio
import json
import statistics
import time

import websockets


async def viewer(url: str, stats: dict, stop: asyncio.Event) -> None:
    try:
        async with websockets.connect(url, open_timeout=30, max_size=2 ** 22) as ws:
            stats["connected"] += 1
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1)
                except asyncio.TimeoutError:
                    continue
                msg = json.loads(raw)
                if msg.get("type") == "quotes" and "ts" in msg:
                    stats["delays"].append(time.time() - msg["ts"])
    except websockets.ConnectionClosed as e:
        stats["closed"] += 1
        if e.rcvd and e.rcvd.code == 1013:
            stats["dropped_slow"] += 1
    except Exception:  # noqa: BLE001
        stats["failed"] += 1


async def main(url: str, clients: int, seconds: float, ramp: float) -> int:
    stats = {"connected": 0, "closed": 0, "dropped_slow": 0, "failed": 0, "delays": []}
    stop = asyncio.Event()
    tasks = []
    for _ in range(clients):
        tasks.append(asyncio.create_task(viewer(url, stats, stop)))
        await asyncio.sleep(ramp / clients)
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    d = sorted(stats["delays"])
    p50 = statistics.median(d) if d else float("nan")
    p95 = d[int(len(d) * 0.95) - 1] if d else float("nan")
    print(f"clients={clients} connected={stats['connected']} failed={stats['failed']} "
          f"closed={stats['closed']} dropped_slow={stats['dropped_slow']}")
    print(f"messages={len(d)} delay p50={p50:.3f}s p95={p95:.3f}s max={(d[-1] if d else float('nan')):.3f}s")
    ok = stats["connected"] == clients and stats["dropped_slow"] == 0 and d and p95 < 1.0
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8000/ws")
    ap.add_argument("--clients", type=int, default=1000)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--ramp", type=float, default=20, help="seconds to open all clients")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.url, a.clients, a.seconds, a.ramp)))
