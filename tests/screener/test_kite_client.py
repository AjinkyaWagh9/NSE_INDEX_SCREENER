from datetime import date, datetime

import pytest
from kiteconnect import exceptions as kex

from screener.core.kite_client import KiteClient, LiveFeed, Quote, TokenError


class FakeKite:
    def __init__(self, script):
        self.script, self.calls, self.token = list(script), [], None

    def set_access_token(self, t):
        self.token = t

    def profile(self):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def historical_data(self, token, frm, to, interval):
        self.calls.append((token, frm, to, interval))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def client(script):
    sleeps = []
    c = KiteClient("key", "tok", kite=FakeKite(script), sleep=sleeps.append, clock=lambda: 0.0)
    return c, sleeps


def test_missing_key_or_token_is_token_error():
    with pytest.raises(TokenError):
        KiteClient("", "tok", kite=FakeKite([]))
    with pytest.raises(TokenError):
        KiteClient("key", "  ", kite=FakeKite([]))


def test_validate_maps_token_exception():
    c, _ = client([kex.TokenException("expired")])
    with pytest.raises(TokenError):
        c.validate()
    c2, _ = client([{"user_name": "Test User"}])
    assert c2.validate() == "Test User"


def test_daily_bars_maps_candles_and_throttles():
    candles = [{"date": datetime(2026, 11, 19, 0, 0), "open": 1.0, "close": 2.0},
               {"date": datetime(2026, 11, 20, 0, 0), "open": 2.0, "close": 3.0}]
    c, sleeps = client([candles, candles])
    bars = c.daily_bars(256265, date(2026, 11, 1), date(2026, 11, 20))
    assert [(b.date, b.open, b.close) for b in bars] == [(date(2026, 11, 19), 1.0, 2.0),
                                                         (date(2026, 11, 20), 2.0, 3.0)]
    assert c.kite.calls[0] == (256265, date(2026, 11, 1), date(2026, 11, 20), "day")
    c.daily_bars(256265, date(2026, 11, 1), date(2026, 11, 20))
    assert sleeps and sleeps[0] == pytest.approx(1 / 3)   # clock frozen -> must wait


def test_daily_bars_retries_network_errors_then_succeeds():
    c, sleeps = client([kex.NetworkException("429"), [{"date": date(2026, 11, 20), "open": 1, "close": 2}]])
    assert len(c.daily_bars(1, date(2026, 11, 1), date(2026, 11, 20))) == 1
    assert 1 in sleeps                                       # backoff 2**0


def test_daily_bars_token_error_is_not_retried():
    c, _ = client([kex.TokenException("bad")])
    with pytest.raises(TokenError):
        c.daily_bars(1, date(2026, 11, 1), date(2026, 11, 20))


def test_daily_bars_chunks_long_history_requests():
    from datetime import timedelta
    start = date(2011, 11, 1)
    end = date(2026, 11, 1)
    c, _ = client([
        [{"date": date(2012, 1, 1), "open": 1, "close": 10}],
        [{"date": date(2018, 1, 1), "open": 1, "close": 20}],
        [{"date": date(2024, 1, 1), "open": 1, "close": 30}],
    ])
    bars = c.daily_bars(256265, start, end)
    assert len(c.kite.calls) == 3
    assert c.kite.calls[0][1] == start and c.kite.calls[-1][2] == end
    assert all((call[2] - call[1]).days < 1900 for call in c.kite.calls)
    assert c.kite.calls[1][1] == c.kite.calls[0][2] + timedelta(days=1)
    assert [b.close for b in bars] == [10.0, 20.0, 30.0]


def test_quote_from_tick():
    q = Quote.from_tick({"instrument_token": 256265, "last_price": 101.5,
                         "ohlc": {"open": 100.0, "close": 99.0},
                         "exchange_timestamp": datetime(2026, 11, 23, 10, 0)})
    assert (q.instrument_token, q.last_price, q.open, q.prev_close) == (256265, 101.5, 100.0, 99.0)


def test_quote_from_tick_without_timestamp():
    # KiteTicker ticks in MODE_QUOTE do not contain exchange_timestamp or timestamp
    q = Quote.from_tick({"instrument_token": 262409, "last_price": 28478.95,
                         "ohlc": {"open": 28478.95, "close": 28381.35}})
    assert q.timestamp is not None
    assert q.last_price == 28478.95
    assert q.open == 28478.95


class FakeWS:
    MODE_QUOTE = "quote"

    def __init__(self):
        self.subscribed, self.mode = None, None

    def subscribe(self, tokens):
        self.subscribed = tokens

    def set_mode(self, mode, tokens):
        self.mode = (mode, tokens)


class FakeTicker:
    def __init__(self, api_key, token):
        self.args, self.connected, self.closed = (api_key, token), False, False

    def connect(self, threaded=False):
        self.connected = threaded

    def close(self):
        self.closed = True


def test_live_feed_subscribes_and_forwards_ticks():
    got, status = [], []
    feed = LiveFeed("key", "tok", [256265], on_quotes=got.extend,
                    on_status=lambda s, m: status.append(s), ticker_factory=FakeTicker)
    feed.start()
    kt = feed._kt
    assert kt.connected is True
    ws = FakeWS()
    kt.on_connect(ws, {})
    assert ws.subscribed == [256265] and ws.mode == ("quote", [256265]) and status == ["live"]
    kt.on_ticks(ws, [{"instrument_token": 256265, "last_price": 1.0}, {"instrument_token": 9}])
    assert [q.instrument_token for q in got] == [256265]     # ticks without a price are ignored
    kt.on_error(ws, 403, "TokenException")
    assert status[-1] == "error"
    feed.stop()
    assert kt.closed


# ---------- option B: log in inside the app ----------
from screener.core.kite_client import exchange_request_token, extract_request_token, login_url


class FakeSessionKite:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def generate_session(self, request_token, api_secret):
        self.calls.append((request_token, api_secret))
        if self.error:
            raise self.error
        return self.result


def test_extract_request_token_from_redirect_url_or_text():
    url = "http://127.0.0.1/?action=login&type=login&status=success&request_token=AbC123xyz"
    assert extract_request_token(url) == "AbC123xyz"
    assert extract_request_token("  request_token=Zz9&status=success ") == "Zz9"
    assert extract_request_token("Gqls1qM6r1qfOngZL2kQKMaxiYWM5I8J") is None   # plain access token


def test_login_url_uses_api_key():
    assert login_url("mykey") == "https://kite.zerodha.com/connect/login?api_key=mykey&v=3"


def test_exchange_returns_access_token():
    kite = FakeSessionKite(result={"access_token": "ACCESS1", "user_name": "T"})
    url = "http://127.0.0.1/?status=success&request_token=REQ1"
    assert exchange_request_token("key", "secret", url, kite=kite) == "ACCESS1"
    assert kite.calls == [("REQ1", "secret")]


def test_exchange_errors_are_token_errors():
    with pytest.raises(TokenError, match="secret"):
        exchange_request_token("key", "", "request_token=R", kite=FakeSessionKite())
    with pytest.raises(TokenError, match="request_token"):
        exchange_request_token("key", "secret", "no token here", kite=FakeSessionKite())
    with pytest.raises(TokenError):
        exchange_request_token("key", "secret", "request_token=R",
                               kite=FakeSessionKite(error=kex.TokenException("used or expired")))
