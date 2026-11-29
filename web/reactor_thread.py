"""One long-lived Twisted reactor thread for the live feed.

KiteTicker.connect(threaded=True) starts the reactor only on its first call; later calls run
connectWS() on the calling thread, which schedules work with callLater(0) and does not wake an idle
reactor, so the next day's connect never happens. Instead we start the reactor once here and run
every feed start()/stop() on the reactor thread via callFromThread. With the reactor already
running, KiteTicker.connect() skips its own `if not reactor.running:` branch and never calls
reactor.run() again. Twisted is imported lazily so tests with fake feeds never touch the reactor."""
import logging
import threading

log = logging.getLogger(__name__)

REACTOR_START_TIMEOUT_S = 10.0

_lock = threading.Lock()
_thread: "threading.Thread | None" = None


def ensure_reactor(timeout: float = REACTOR_START_TIMEOUT_S) -> None:
    """Start the global reactor in a daemon thread (once per process) and wait until it runs."""
    global _thread
    from twisted.internet import reactor

    with _lock:
        if _thread is None:
            _thread = threading.Thread(target=reactor.run, kwargs={"installSignalHandlers": False},
                                       name="twisted-reactor", daemon=True)
            _thread.start()
    started = threading.Event()
    reactor.callFromThread(started.set)  # runs once the reactor loop is up
    if not started.wait(timeout) or not reactor.running:
        raise RuntimeError(f"Twisted reactor did not start within {timeout:.0f} s")


class ReactorFeed:
    """Wraps a LiveFeed-compatible factory so start()/stop() run on the reactor thread."""

    def __init__(self, factory, *args, **kwargs):
        self._on_status = kwargs.get("on_status")
        self._inner = factory(*args, **kwargs)

    def start(self) -> None:
        from twisted.internet import reactor
        ensure_reactor()
        reactor.callFromThread(self._start_on_reactor)

    def stop(self) -> None:
        from twisted.internet import reactor
        reactor.callFromThread(self._stop_on_reactor)

    # Errors on the reactor thread never reach the caller, so report them here (Python logging, so
    # RedactTokens applies) and keep the reactor alive.
    def _start_on_reactor(self) -> None:
        try:
            self._inner.start()
        except Exception:  # noqa: BLE001
            log.exception("Live feed failed to start")
            if self._on_status is not None:
                self._on_status("error", "start failed")

    def _stop_on_reactor(self) -> None:
        try:
            self._inner.stop()
        except Exception:  # noqa: BLE001
            log.exception("Live feed failed to stop")
