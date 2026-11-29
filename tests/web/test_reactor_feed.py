"""ReactorFeed against a real Twisted reactor (the bug only shows with a real, idle reactor).

The reactor can run only once per process, so it is started once and never stopped. Other tests use
fake feed factories and never touch it."""
import queue
import socket
import threading
import time

import pytest

from web.reactor_thread import ReactorFeed, ensure_reactor

CONNECT_TIMEOUT = 5.0


class TcpServer:
    """Plain-socket TCP server in a thread; records every accepted connection."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted: "queue.Queue[socket.socket]" = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.accepted.put(conn)

    def wait_connection(self, timeout=CONNECT_TIMEOUT):
        return self.accepted.get(timeout=timeout)

    def close(self):
        self._stop.set()
        self._thread.join(2)
        self.sock.close()
        while not self.accepted.empty():
            self.accepted.get().close()


class TcpFeed:
    """Minimal LiveFeed stand-in: start() opens a TCP connection, stop() drops it. Like KiteTicker,
    it calls the reactor directly from whatever thread runs start()/stop()."""

    def __init__(self, port: int):
        from twisted.internet import protocol

        self.port = port
        self.connected = threading.Event()
        self.lost = threading.Event()
        self.proto = None
        feed = self

        class Proto(protocol.Protocol):
            def connectionMade(self):
                feed.proto = self
                feed.connected.set()

            def connectionLost(self, reason=None):
                feed.lost.set()

        self.factory = protocol.ClientFactory.forProtocol(Proto)
        self.connector = None

    def start(self):
        from twisted.internet import reactor
        self.connector = reactor.connectTCP("127.0.0.1", self.port, self.factory)

    def stop(self):
        if self.proto is not None:
            self.proto.transport.loseConnection()
        elif self.connector is not None:
            self.connector.disconnect()


def in_worker(fn):
    """Run fn on a plain thread, like asyncio.to_thread / KiteSessionManager do."""
    t = threading.Thread(target=fn)
    t.start()
    t.join(5)


def wait_idle(baseline_readers: int, timeout=5.0):
    """Wait until the reactor holds no connections or timers beyond its baseline, then a bit more."""
    from twisted.internet import reactor
    from twisted.internet.threads import blockingCallFromThread

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        busy = blockingCallFromThread(reactor, lambda: (len(reactor.getReaders()), len(reactor.getWriters()),
                                                        len(reactor.getDelayedCalls())))
        if busy == (baseline_readers, 0, 0):
            time.sleep(0.5)  # let the reactor fall back into its blocking select()
            return
        time.sleep(0.05)
    raise AssertionError(f"reactor never went idle: {busy}")


@pytest.fixture(scope="module")
def reactor_baseline():
    from twisted.internet import reactor
    from twisted.internet.threads import blockingCallFromThread

    ensure_reactor()
    ensure_reactor()  # idempotent
    assert reactor.running
    return blockingCallFromThread(reactor, lambda: len(reactor.getReaders()))


@pytest.fixture
def server():
    s = TcpServer()
    yield s
    s.close()


def test_second_connect_after_idle_reactor_arrives(reactor_baseline, server):
    first = ReactorFeed(TcpFeed, server.port)
    in_worker(first.start)
    server.wait_connection()
    assert first._inner.connected.wait(CONNECT_TIMEOUT)

    in_worker(first.stop)
    assert first._inner.lost.wait(CONNECT_TIMEOUT)
    wait_idle(reactor_baseline)

    second = ReactorFeed(TcpFeed, server.port)
    in_worker(second.start)
    server.wait_connection()  # raises queue.Empty if the connect never happens
    assert second._inner.connected.wait(CONNECT_TIMEOUT)
    in_worker(second.stop)
    assert second._inner.lost.wait(CONNECT_TIMEOUT)
    wait_idle(reactor_baseline)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="the bug ReactorFeed fixes: connectTCP from a foreign thread does not wake an idle reactor")
def test_foreign_thread_connect_on_idle_reactor_hangs(reactor_baseline, server):
    from twisted.internet import reactor

    wait_idle(reactor_baseline)
    bare = TcpFeed(server.port)
    try:
        in_worker(bare.start)  # what KiteTicker.connect() does once the reactor is already running
        assert bare.connected.wait(2.0), "connection never started"
    finally:
        reactor.callFromThread(lambda: None)  # wake the reactor so the queued connect runs...
        bare.connected.wait(CONNECT_TIMEOUT)
        reactor.callFromThread(bare.stop)  # ...and drop it, leaving the reactor clean for other tests
        bare.lost.wait(CONNECT_TIMEOUT)


def test_app_wraps_only_the_default_live_feed(tmp_path):
    from screener.core.kite_client import LiveFeed
    from web.app import create_app
    from web.settings import Settings

    env = {"DATA_DIR": str(tmp_path / "a"), "SEED_FUNDS_PATH": str(tmp_path / "none.xlsx")}
    factory = create_app(Settings.from_env(env), start_background=False).state.ctx.kite._feed_factory
    assert factory.func is ReactorFeed and factory.args == (LiveFeed,)

    custom = object()
    env["DATA_DIR"] = str(tmp_path / "b")
    app = create_app(Settings.from_env(env), kite_kwargs={"feed_factory": custom}, start_background=False)
    assert app.state.ctx.kite._feed_factory is custom


class BrokenFeed:
    def __init__(self, *args, on_status=None, **kwargs):
        pass

    def start(self):
        raise RuntimeError("boom")

    def stop(self):
        raise RuntimeError("boom on stop")


def test_start_and_stop_errors_are_logged_and_reported(reactor_baseline, caplog):
    statuses, done = [], threading.Event()

    def on_status(state, message):
        statuses.append((state, message))
        done.set()

    feed = ReactorFeed(BrokenFeed, "key", "token", [], on_quotes=lambda q: None, on_status=on_status)
    with caplog.at_level("ERROR", logger="web.reactor_thread"):
        in_worker(feed.start)
        assert done.wait(CONNECT_TIMEOUT)
        in_worker(feed.stop)
        wait_idle(reactor_baseline)
    assert statuses == [("error", "start failed")]
    messages = [r.getMessage() for r in caplog.records]
    assert "Live feed failed to start" in messages and "Live feed failed to stop" in messages
