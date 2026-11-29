"""The one Zerodha session for the whole app.

Login: the admin's browser goes to Kite with a single-use `state`; Kite redirects back with
`request_token` + `state`; we check the state, exchange the token, check the Zerodha user id,
store the access token encrypted and start the single LiveFeed. Tokens die at 06:00 IST."""
import logging
import secrets
import threading
from datetime import date, datetime, time as dtime, timedelta
from typing import Callable, Optional
from urllib.parse import quote

from cryptography.fernet import InvalidToken
from kiteconnect import KiteConnect
from kiteconnect import exceptions as kex

from screener.core.config import IST, now_ist
from screener.core.kite_client import KiteClient, LiveFeed, TokenError, extract_request_token

log = logging.getLogger(__name__)

STATE_TTL_S = 600
RESET_TIME = dtime(6, 0)
OFFLINE_MESSAGE = "Live prices resume after the daily login - showing last closing values"
_PUBLIC_MESSAGES = {"live": "Live", "busy": "Connecting to live feed…",
                    "reconnecting": "Reconnecting to live feed…"}


def trading_day(now: datetime) -> date:
    """Kite tokens are valid until 06:00 IST the next morning."""
    return (now.astimezone(IST) - timedelta(hours=6)).date()


def valid_until(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), RESET_TIME, tzinfo=IST)


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True).start()


class KiteLoginError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class KiteSessionManager:
    def __init__(self, settings, db, service, broadcaster, fernet, *, kite_factory=KiteConnect,
                 client_factory=KiteClient, feed_factory=LiveFeed, clock: Callable[[], datetime] = now_ist,
                 run_in_thread: Callable[[Callable[[], None]], None] = _thread):
        self._s, self._db, self._service, self._bc, self._fernet = settings, db, service, broadcaster, fernet
        self._kite_factory, self._client_factory, self._feed_factory = kite_factory, client_factory, feed_factory
        self._clock, self._run_in_thread = clock, run_in_thread
        # Guards _feed/_gen/kite_user_id/day and the kite_token row. Re-entrant so _activate can hold it
        # across persist + _launch (+ clear on failure). Never held across Zerodha network calls.
        self._session_lock = threading.RLock()
        self._loop = None
        self._gen = 0
        self._feed = None
        self.kite_user_id: Optional[str] = None
        self.day: Optional[date] = None
        self.feed_state, self.feed_message = "offline", "Not connected"
        self.last_tick: Optional[datetime] = None

    def attach_loop(self, loop) -> None:
        self._loop = loop

    # ---------- state ----------
    @property
    def connected(self) -> bool:
        return self._feed is not None and self.day == trading_day(self._clock())

    def status(self) -> dict:
        return {"connected": self.connected, "kite_user_id": self.kite_user_id,
                "valid_until": valid_until(self.day).isoformat() if self.day else None,
                "feed_state": self.feed_state, "feed_message": self.feed_message,
                "last_tick": self.last_tick.isoformat() if self.last_tick else None}

    def has_stored_token(self) -> bool:
        return self._db.query_one("SELECT 1 FROM kite_token WHERE id=1") is not None

    # ---------- login ----------
    def _require_config(self) -> None:
        if not (self._s.kite_api_key and self._s.kite_api_secret):
            raise KiteLoginError("not_configured", "Kite API key/secret are not configured on the server.")

    def start_login(self, admin_id: int) -> str:
        self._require_config()
        state = secrets.token_urlsafe(24)
        self._db.insert("INSERT INTO kite_state(state, admin_id, created_at) VALUES (?,?,?)",
                        (state, admin_id, self._db.clock()))
        base = self._kite_factory(api_key=self._s.kite_api_key).login_url()
        return f"{base}&redirect_params={quote('state=' + state, safe='')}"

    def _consume_state(self, admin_id: int, state: str) -> None:
        state = state or ""
        # One conditional DELETE: exactly one concurrent caller can consume a given state.
        n = self._db.execute("DELETE FROM kite_state WHERE state=? AND admin_id=? AND created_at >= ?",
                             (state, admin_id, self._db.clock() - STATE_TTL_S))
        if n != 1:
            self._db.execute("DELETE FROM kite_state WHERE state=?", (state,))  # burn wrong-admin / stale
            raise KiteLoginError("bad_state", "This login link has expired. Click Connect Zerodha again.")

    def _exchange(self, request_token: str) -> tuple[str, str]:
        if not request_token or not request_token.isalnum():
            raise KiteLoginError("bad_token", "Zerodha did not send a valid login token. Please try again.")
        kite = self._kite_factory(api_key=self._s.kite_api_key)
        try:
            sess = kite.generate_session(request_token, api_secret=self._s.kite_api_secret)
        except kex.TokenException as e:
            raise KiteLoginError("exchange_failed", "Zerodha rejected the login (it expired or was already "
                                                    "used). Click Connect Zerodha again.") from e
        except Exception as e:  # noqa: BLE001 - network / Kite outage
            log.exception("Kite generate_session failed")
            raise KiteLoginError("exchange_failed", "Could not reach Zerodha. Please try again.") from e
        access = sess.get("access_token") if isinstance(sess, dict) else None
        if not access:
            log.error("Kite generate_session returned no access token")
            raise KiteLoginError("exchange_failed", "Zerodha did not return a session. Please try again.")
        return access, str(sess.get("user_id", "")).upper()

    def complete_login(self, admin_id: int, request_token: str, state: str) -> str:
        self._require_config()
        self._consume_state(admin_id, state)
        access, user_id = self._exchange(request_token)
        return self._activate(access, user_id)

    def connect_pasted(self, text: str) -> str:
        """Fallback: the admin pastes the redirected address or a raw access token."""
        self._require_config()
        text = (text or "").strip()
        rt = extract_request_token(text)
        if rt:
            access, user_id = self._exchange(rt)
            return self._activate(access, user_id)
        try:
            user_id = str(self._client_factory(self._s.kite_api_key, text).kite.profile()["user_id"]).upper()
        except Exception as e:  # noqa: BLE001
            raise KiteLoginError("invalid_token", "That token was not accepted by Zerodha.") from e
        return self._activate(text, user_id)

    def _activate(self, access_token: str, user_id: str) -> str:
        if not self._s.user_allowed(user_id):
            raise KiteLoginError("user_not_allowed", f"Zerodha account {user_id or '?'} is not allowed for this app.")
        client = self._client_factory(self._s.kite_api_key, access_token)
        try:
            client.validate()
        except TokenError as e:
            raise KiteLoginError("invalid_token", "Zerodha did not accept the session. Please try again.") from e
        except Exception as e:  # noqa: BLE001 - network / Kite outage
            log.exception("Kite session validation failed")
            raise KiteLoginError("exchange_failed", "Could not reach Zerodha. Please try again.") from e
        day = trading_day(self._clock())
        enc = self._fernet.encrypt(access_token.encode())
        with self._session_lock:
            self._db.execute(
                "INSERT INTO kite_token(id, enc_token, kite_user_id, trading_day, created_at) VALUES (1,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET enc_token=excluded.enc_token, kite_user_id=excluded.kite_user_id, "
                "trading_day=excluded.trading_day, created_at=excluded.created_at",
                (enc, user_id, day.isoformat(), self._db.clock()))
            try:
                self._launch(self._feed_factory, access_token, user_id, day)
            except Exception as e:  # noqa: BLE001 - feed factory / start failed
                log.exception("Starting the live feed failed")
                self.clear("launch_failed")
                raise KiteLoginError("exchange_failed", "Could not start the live feed. Please try again.") from e
        self._run_in_thread(lambda: self._backfill(client))
        return user_id

    # ---------- restore / expiry ----------
    def restore(self) -> bool:
        row = self._db.query_one("SELECT enc_token, kite_user_id, trading_day FROM kite_token WHERE id=1")
        if row is None:
            return False
        day = trading_day(self._clock())
        if row["trading_day"] != day.isoformat():
            self._clear_if_stored(row["enc_token"], "expired")
            return False
        if not self._s.user_allowed(row["kite_user_id"]):
            self._clear_if_stored(row["enc_token"], "user_not_allowed")
            return False
        try:
            token = self._fernet.decrypt(row["enc_token"]).decode()
        except InvalidToken:
            log.warning("Stored Kite token could not be decrypted (TOKEN_ENC_KEY changed?)")
            self._clear_if_stored(row["enc_token"], "undecryptable")
            return False
        client = self._client_factory(self._s.kite_api_key, token)
        try:
            client.validate()
        except TokenError:
            self._clear_if_stored(row["enc_token"], "token_rejected")
            return False
        except Exception:  # noqa: BLE001 - Kite unreachable: keep the token, jobs retry later
            log.warning("Could not validate stored Kite token; will retry", exc_info=True)
            return False
        with self._session_lock:
            current = self._db.query_one("SELECT enc_token FROM kite_token WHERE id=1")
            if current is None or current["enc_token"] != row["enc_token"]:
                return False  # cleared or replaced while we were validating
            try:
                self._launch(self._feed_factory, token, row["kite_user_id"], day)
            except Exception:  # noqa: BLE001
                log.exception("Starting the live feed failed")
                self.clear("launch_failed")
                return False
        self._run_in_thread(lambda: self._backfill(client))
        log.info("Restored Kite session for %s", row["kite_user_id"])
        return True

    def _clear_if_stored(self, enc_token: bytes, reason: str) -> None:
        """Clear only if the stored token is still the one the caller judged; a newer login survives."""
        with self._session_lock:
            current = self._db.query_one("SELECT enc_token FROM kite_token WHERE id=1")
            if current is not None and current["enc_token"] == enc_token:
                self.clear(reason)

    def expire_if_needed(self) -> None:
        if self._feed is not None and self.day != trading_day(self._clock()):
            with self._session_lock:
                if self._feed is not None and self.day != trading_day(self._clock()):
                    self.clear("expired")

    def cleanup_states(self) -> int:
        return self._db.execute("DELETE FROM kite_state WHERE created_at < ?", (self._db.clock() - STATE_TTL_S,))

    def start_fake(self, feed_factory) -> None:
        """Dev / load test only: synthetic ticks without Zerodha."""
        self._launch(feed_factory, "fake", "FAKE", trading_day(self._clock()))

    # ---------- feed ----------
    def _launch(self, factory, token: str, user_id: str, day: date) -> None:
        """Atomic w.r.t. clear/stop/other launches: every feed created is either self._feed or stopped.
        feed.start() only spawns KiteTicker's thread, so holding the lock across it is cheap."""
        with self._session_lock:
            old, self._feed = self._feed, None
            self._gen += 1
            gen = self._gen
            self.kite_user_id, self.day = user_id, day
            if old is not None:
                self._safe_stop(old)
            holder: list = []  # the feed object, bound right after creation so callbacks can stop it
            feed = factory(self._s.kite_api_key or "fake", token, self._service.kite_tokens(),
                           on_quotes=self._quotes_cb(gen, holder), on_status=self._status_cb(gen, holder))
            holder.append(feed)
            self._feed = feed
            self.feed_state, self.feed_message = "busy", "Connecting"
            self._bc.publish_status("busy", _PUBLIC_MESSAGES["busy"])
            feed.start()

    def _stop_stale(self, holder: list) -> None:
        """KiteTicker.close() before the handshake only stops reconnecting; the socket still opens and
        streams. A callback from a stale generation therefore stops its feed again (idempotent, cheap)."""
        if holder and holder[0] is not self._feed:
            self._safe_stop(holder[0])

    def _quotes_cb(self, gen: int, holder: list):
        def on_quotes(quotes) -> None:
            if gen != self._gen:
                self._stop_stale(holder)
                return
            self._call_on_loop(self._apply_quotes, gen, quotes)
        return on_quotes

    def _apply_quotes(self, gen: int, quotes) -> None:
        if gen != self._gen:
            return
        changed = self._service.apply_quotes(quotes)
        self.last_tick = self._clock()
        if changed:
            self._bc.mark_changed(changed)

    def _status_cb(self, gen: int, holder: list):
        def on_status(state: str, message: str) -> None:
            if gen != self._gen:
                self._stop_stale(holder)
                return
            self.feed_state, self.feed_message = state, message or state
            if state == "error" and "403" in (message or ""):
                self._call_on_loop(self._clear_if_current, gen)
                return
            public = _PUBLIC_MESSAGES.get(state, "Live feed interrupted - showing last prices")
            self._bc.publish_status(state, public if self.connected else OFFLINE_MESSAGE)
        return on_status

    def _clear_if_current(self, gen: int) -> None:
        if gen == self._gen:
            self.clear("token_rejected")

    def _call_on_loop(self, fn, *args) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(fn, *args)
        else:
            fn(*args)

    def _backfill(self, client) -> None:
        try:
            self._service.backfill_kite(client, self._clock().date())
            self._bc.mark_all()
        except TokenError:
            log.warning("Kite rejected the token during history backfill")
        except Exception:  # noqa: BLE001
            log.exception("History backfill failed")

    @staticmethod
    def _safe_stop(feed) -> None:
        try:
            feed.stop()
        except Exception:  # noqa: BLE001
            log.warning("Stopping the live feed failed", exc_info=True)

    def clear(self, reason: str = "cleared") -> None:
        with self._session_lock:
            feed, self._feed = self._feed, None
            self._gen += 1
            actor = self.kite_user_id
            self.kite_user_id, self.day = None, None
            if feed is not None:
                self._safe_stop(feed)
            deleted = self._db.execute("DELETE FROM kite_token WHERE id=1")
            # Audit when a session existed in memory or only on disk (e.g. restore() of an expired row).
            if actor is not None or deleted:
                self._db.audit("kite_token_expired", actor=actor, detail=reason)
            self.feed_state, self.feed_message = "offline", "Not connected"
            self._bc.publish_status("offline", OFFLINE_MESSAGE)

    def stop(self) -> None:
        with self._session_lock:
            feed, self._feed = self._feed, None
            self._gen += 1
            if feed is not None:
                self._safe_stop(feed)
