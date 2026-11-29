"""In-memory stand-ins for kiteconnect / KiteClient / LiveFeed."""
from kiteconnect import exceptions as kex

from screener.core.kite_client import TokenError


class _FakeKiteConnect:
    def __init__(self, owner, api_key):
        self.owner, self.api_key = owner, api_key

    def login_url(self):
        return f"https://kite.zerodha.com/connect/login?api_key={self.api_key}&v=3"

    def generate_session(self, request_token, api_secret):
        if request_token not in self.owner.sessions:
            raise kex.TokenException("Token is invalid or has expired.")
        access, user = self.owner.sessions[request_token]
        return {"access_token": access, "user_id": user}


class _FakeClient:
    def __init__(self, owner, access_token):
        self.owner, self.token = owner, access_token
        self.kite = self

    def validate(self):
        if self.token not in self.owner.valid:
            raise TokenError("Token invalid or expired")
        return "Test User"

    def profile(self):
        if self.token not in self.owner.valid:
            raise kex.TokenException("bad token")
        return {"user_id": self.owner.valid[self.token]}

    def daily_bars(self, instrument_token, start, end):
        return []


class _FakeFeed:
    def __init__(self, access_token, tokens, on_quotes, on_status):
        self.access_token, self.tokens = access_token, tokens
        self.on_quotes, self.on_status = on_quotes, on_status
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeKite:
    def __init__(self):
        self.sessions = {}
        self.valid = {}
        self.feeds = []

    def kite_factory(self, api_key):
        return _FakeKiteConnect(self, api_key)

    def client_factory(self, api_key, access_token):
        return _FakeClient(self, access_token)

    def feed_factory(self, api_key, access_token, tokens, on_quotes, on_status):
        f = _FakeFeed(access_token, list(tokens), on_quotes, on_status)
        self.feeds.append(f)
        return f
