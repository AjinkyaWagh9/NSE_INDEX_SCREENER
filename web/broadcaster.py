"""Fan-out of live rows to every viewer WebSocket.

Ticks only mark rows as changed; once per `interval` the changed rows are built once and one
message is queued per client. Each client has a small bounded queue; a client that falls behind
is dropped (its sender closes the socket with 1013) so it can never slow anyone else down."""
import asyncio
import logging
import threading
import time
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

CLOSE = object()  # sentinel: tells a client's sender task to close the socket


class Client:
    def __init__(self, queue_size: int):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
        self.dropped = False


class Broadcaster:
    def __init__(self, build_rows: Callable[[Optional[Iterable[str]]], list[dict]], *,
                 interval: float = 1.0, queue_size: int = 8, now_str: Callable[[], str],
                 clock: Callable[[], float] = time.time,
                 on_flush: Optional[Callable[[Optional[list[str]]], list[dict]]] = None):
        self._build_rows = build_rows
        self.interval, self._queue_size = interval, queue_size
        self._now_str, self._clock = now_str, clock
        self._on_flush = on_flush
        self._clients: set[Client] = set()
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._full = False
        self._snapshot: list[dict] = []
        self._pos: dict[str, int] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.updated_at = "—"
        self._status_pair = ("offline", "Not connected")  # (state, message), replaced atomically

    def start(self, loop: Optional[asyncio.AbstractEventLoop]) -> None:
        self._loop = loop
        self._set_snapshot(self._build_rows(None))

    def _set_snapshot(self, rows: list[dict]) -> None:
        self._snapshot = rows
        self._pos = {r["id"]: i for i, r in enumerate(rows)}

    # ---------- producers (any thread) ----------
    def mark_changed(self, ids: Iterable[str]) -> None:
        with self._lock:
            self._pending.update(ids)

    def mark_all(self) -> None:
        with self._lock:
            self._full = True

    def publish_status(self, state: str, message: str) -> None:
        self._status_pair = (state, message)
        msg = self.status
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._enqueue_all, msg)
            except RuntimeError:  # loop closed in the meantime
                pass

    def publish_alerts(self, alerts: list[dict]) -> None:
        if not alerts:
            return
        msg = {"type": "ema_alerts", "alerts": alerts}
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._enqueue_all, msg)
            except RuntimeError:  # loop closed in the meantime
                pass
        else:
            self._enqueue_all(msg)

    # ---------- readers ----------
    @property
    def status(self) -> dict:
        state, message = self._status_pair
        return {"type": "status", "state": state, "message": message, "updated_at": self.updated_at}

    def snapshot(self) -> list[dict]:
        return self._snapshot

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def register(self) -> Client:
        c = Client(self._queue_size)
        self._clients.add(c)
        return c

    def unregister(self, client: Client) -> None:
        self._clients.discard(client)

    # ---------- flushing (event loop) ----------
    def flush(self) -> bool:
        with self._lock:
            ids, full = self._pending, self._full
            self._pending, self._full = set(), False
        if not full and not ids:
            return False
        try:
            changed = self._build_rows(None if full else sorted(ids))
        except Exception:
            with self._lock:  # keep the changes for the next flush
                self._pending |= ids
                self._full = self._full or full
            raise
        if full:
            self._set_snapshot(changed)
        else:
            snap = list(self._snapshot)
            for r in changed:
                i = self._pos.get(r["id"])
                if i is not None:
                    snap[i] = r
            self._snapshot = snap
        self.updated_at = self._now_str()
        self._enqueue_all({"type": "quotes", "rows": changed, "updated_at": self.updated_at,
                           "ts": self._clock()})
        if self._on_flush is not None:
            try:
                new_alerts = self._on_flush(None if full else sorted(ids))
            except Exception:  # noqa: BLE001 - alert evaluation must never break quote broadcast
                log.exception("on_flush alert evaluation failed")
            else:
                if new_alerts:
                    self._enqueue_all({"type": "ema_alerts", "alerts": new_alerts})
        return True

    def _enqueue_all(self, msg: dict) -> None:
        for c in list(self._clients):
            try:
                c.queue.put_nowait(msg)
            except asyncio.QueueFull:
                self._drop(c)

    def _drop(self, c: Client) -> None:
        log.info("Dropped slow WebSocket client (queue full)")
        self._clients.discard(c)
        c.dropped = True
        while not c.queue.empty():
            c.queue.get_nowait()
        c.queue.put_nowait(CLOSE)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - never let the broadcast loop die
                log.exception("broadcast flush failed")
