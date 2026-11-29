"""Synthetic tick stream with LiveFeed's interface, for local development and load tests.
Enabled only with FAKE_FEED=1 (refused in prod by Settings)."""
import random
import threading

from screener.core.config import now_ist
from screener.core.kite_client import Quote


class FakeFeed:
    def __init__(self, api_key, access_token, tokens, on_quotes, on_status, interval: float = 0.25):
        self._tokens = list(tokens)
        self._on_quotes, self._on_status = on_quotes, on_status
        self._interval = interval
        self._stop = threading.Event()
        self._prices = {t: 1000.0 for t in self._tokens}

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        self._on_status("live", "")
        rng = random.Random()
        while not self._stop.wait(self._interval):
            ts = now_ist().replace(tzinfo=None)
            quotes = []
            for t in self._tokens:
                self._prices[t] *= 1 + rng.uniform(-0.0005, 0.0005)
                quotes.append(Quote(t, round(self._prices[t], 2), 1000.0, 1000.0, ts))
            self._on_quotes(quotes)

    def stop(self) -> None:
        self._stop.set()
