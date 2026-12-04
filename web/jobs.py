"""Background schedule (IST), run every 30 s by one asyncio task. Each job catches its own errors."""
import asyncio
import logging
import threading
from datetime import datetime, time as dtime, timedelta
from typing import Callable, Optional

from screener.core.config import MARKET_CLOSE, MARKET_OPEN, now_ist

log = logging.getLogger(__name__)

AMFI_TIME = dtime(8, 0)
NOT_CONNECTED_ALERT_TIME = dtime(9, 20)
CLOSE_CAPTURE_END = dtime(16, 0)
FEED_DOWN_AFTER = timedelta(minutes=10)
RESTORE_EVERY = timedelta(minutes=5)
CLEANUP_EVERY = timedelta(hours=1)
AMFI_RETRY_EVERY = timedelta(minutes=15)
VALUATION_READY = dtime(18, 30)        # NSE's daily index closing file is out by this time
VALUATION_RETRY_EVERY = timedelta(hours=1)
JOB_TIMEOUT = 120  # seconds per job per tick
# A timed-out AMFI worker keeps running; this stops a retry from overlapping it.
_AMFI_LOCK = threading.Lock()


class Jobs:
    def __init__(self, service, kite, auth, alerts, amfi_fetch, *, on_data_changed: Callable[[], None],
                 clock: Callable[[], datetime] = now_ist, to_thread=asyncio.to_thread,
                 valuation=None, valuation_fetch: Optional[Callable] = None):
        self._service, self._kite, self._auth, self._alerts = service, kite, auth, alerts
        self._amfi_fetch, self._on_data_changed = amfi_fetch, on_data_changed
        self._clock, self._to_thread = clock, to_thread
        self._valuation, self._valuation_fetch = valuation, valuation_fetch
        self._valuation_last: Optional[datetime] = None
        self._amfi_last: Optional[datetime] = None
        self._amfi_failed = False
        self._restore_last: Optional[datetime] = None
        self._cleanup_last: Optional[datetime] = None
        self._not_live_since: Optional[datetime] = None

    async def tick(self) -> None:
        now = self._clock()
        # Session jobs first so a slow AMFI download never delays restore-on-boot.
        # P/E-P/B before AMFI: it is one or two requests, AMFI can take minutes on a cold start.
        for job in (self._expiry, self._restore, self._valuation_job, self._amfi, self._closes,
                    self._alerts_job, self._cleanup):
            try:
                # On timeout wait_for cancels the await, but a to_thread worker cannot be interrupted and
                # keeps running in the background until it finishes; that is acceptable here.
                await asyncio.wait_for(job(now), timeout=JOB_TIMEOUT)
            except TimeoutError:
                log.error("background job %s timed out after %s s", job.__name__, JOB_TIMEOUT)
            except Exception:  # noqa: BLE001
                log.exception("background job %s failed", job.__name__)

    async def run(self, interval: float = 30.0) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(interval)

    async def _amfi(self, now: datetime) -> None:
        eight = now.replace(hour=AMFI_TIME.hour, minute=AMFI_TIME.minute, second=0, microsecond=0)
        if self._amfi_last is None:
            due = True
        elif self._amfi_failed:
            due = now - self._amfi_last >= AMFI_RETRY_EVERY
        else:
            due = now >= eight and self._amfi_last < eight
        if not due:
            return
        self._amfi_last = now
        try:
            failed = await self._to_thread(self._refresh_amfi_locked)
        except BaseException:  # includes the cancellation from a job timeout
            self._amfi_failed = True
            raise
        if failed is None:
            log.warning("AMFI refresh skipped: an earlier refresh is still running")
            self._amfi_failed = True  # retry after AMFI_RETRY_EVERY
            return
        self._on_data_changed()
        # Retry soon if any index failed; ones that succeeded are served from the NAV cache.
        self._amfi_failed = bool(failed)
        if failed:
            log.warning("AMFI refresh: %d index(es) failed (%s); retrying in %d min", len(failed),
                        ", ".join(failed[:5]), AMFI_RETRY_EVERY.seconds // 60)

    def _refresh_amfi_locked(self) -> Optional[list]:
        """Runs on the worker thread. Returns the failed index ids, or None without refreshing
        if another refresh holds the lock."""
        if not _AMFI_LOCK.acquire(blocking=False):
            return None
        try:
            return list(self._service.refresh_amfi(self._amfi_fetch) or [])
        finally:
            _AMFI_LOCK.release()

    async def _expiry(self, now: datetime) -> None:
        await self._to_thread(self._kite.expire_if_needed)

    async def _restore(self, now: datetime) -> None:
        if self._kite.connected or not self._kite.has_stored_token():
            return
        if self._restore_last is None or now - self._restore_last >= RESTORE_EVERY:
            self._restore_last = now
            await self._to_thread(self._kite.restore)

    async def _closes(self, now: datetime) -> None:
        if self._kite.connected and now.weekday() < 5 and MARKET_CLOSE <= now.time() <= CLOSE_CAPTURE_END:
            if await self._to_thread(self._service.capture_closes, now):
                self._on_data_changed()

    async def _alerts_job(self, now: datetime) -> None:
        weekday = now.weekday() < 5
        if weekday and NOT_CONNECTED_ALERT_TIME <= now.time() < MARKET_CLOSE and not self._kite.connected:
            await self._to_thread(
                self._alerts.notify, "not_connected", "Zerodha not connected",
                                "Nobody has connected Zerodha today, so viewers see last closing values. "
                                "Open /admin and click Connect Zerodha.")
        in_market = weekday and MARKET_OPEN <= now.time() <= MARKET_CLOSE
        if in_market and self._kite.connected and self._kite.feed_state != "live":
            if self._not_live_since is None:
                self._not_live_since = now
            if now - self._not_live_since >= FEED_DOWN_AFTER:
                since = self._not_live_since
                await self._to_thread(self._alerts.notify, f"feed_down_{since:%H%M}", "Live feed down",
                                    f"The Kite live feed has not been live since {since:%H:%M} IST "
                                    f"({self._kite.feed_message}).")
        else:
            self._not_live_since = None

    @staticmethod
    def expected_valuation_day(now: datetime):
        """The latest trading day whose closing file should be out: today after 18:30, else the
        previous weekday. (Holidays just mean an extra hourly try that finds nothing newer.)"""
        d = now.date() if now.time() >= VALUATION_READY else now.date() - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d

    async def _valuation_job(self, now: datetime) -> None:
        if self._valuation is None or self._valuation_fetch is None:
            return
        if self._valuation_last is not None and now - self._valuation_last < VALUATION_RETRY_EVERY:
            return
        cur = self._valuation.current()
        if self._valuation_last is not None and cur is not None and cur.as_of >= self.expected_valuation_day(now):
            return
        self._valuation_last = now
        try:
            snap = await self._to_thread(self._valuation_fetch, now.date())
        except Exception as e:  # noqa: BLE001 - network/blocked: the admin can upload the CSV instead
            log.warning("P/E-P/B fetch from NSE failed (%s); retrying in 1 h. "
                        "Upload the CSV on /admin if this keeps failing.", e)
            return
        if self._valuation.save_if_newer(snap):
            log.info("P/E-P/B updated from NSE (as of %s)", snap.as_of)

    async def _cleanup(self, now: datetime) -> None:
        if self._cleanup_last is None or now - self._cleanup_last >= CLEANUP_EVERY:
            self._cleanup_last = now
            await self._to_thread(self._auth.cleanup)
            await self._to_thread(self._kite.cleanup_states)
