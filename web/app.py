"""Builds the FastAPI app and wires all services together."""
import asyncio
import functools
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from screener.core.amfi_client import fetch_nav_bars
from screener.core.config import now_ist
from screener.core.db import BarStore
from screener.core.kite_client import LiveFeed
from screener.core.service import ScreenerService
from screener.core.universe import load_universe
from web import routes_admin, routes_public
from web.alerts import Alerts
from web.auth import AuthError, AuthService, LoginRateLimiter
from web.broadcaster import Broadcaster
from web.db import Database
from web.deps import AppState
from web.ema_alerts import EmaAlertManager
from web.fake_feed import FakeFeed
from web.funds import FundsStore, SheetError
from web.jobs import Jobs
from web.kite_session import KiteSessionManager
from web.reactor_thread import ReactorFeed
from web.rows import make_row_builder
from web.settings import Settings
from web.upload_guard import UploadGuard
from web.valuation import ValuationStore
from web.valuation import fetch_latest as fetch_valuation

log = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent / "static"


class NoCacheStaticFiles(StaticFiles):
    """Browsers revalidate every time (ETag -> 304), so a deploy is visible immediately."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _bootstrap_admin(settings: Settings, auth: AuthService, db: Database) -> None:
    """Create the env-configured admin if missing. Never changes an existing admin's password."""
    name = settings.admin_bootstrap_username
    if not name or name in auth.list_admins():
        return
    try:
        auth.create_admin(name, settings.admin_bootstrap_password)
    except AuthError as e:
        log.error("Admin bootstrap failed: %s", e)
        return
    db.audit("admin_bootstrap", name, detail="created from ADMIN_BOOTSTRAP_* settings")
    log.info("Created admin '%s' from ADMIN_BOOTSTRAP_* settings", name)


def create_app(settings: Settings, *, kite_kwargs: Optional[dict] = None,
               start_background: bool = True, valuation_fetch: Optional[Callable] = None) -> FastAPI:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    universe = load_universe()
    store = BarStore(settings.data_dir / "screener.db")
    service = ScreenerService(universe, store)
    db = Database(settings.data_dir / "app.db")
    auth = AuthService(db)
    funds = FundsStore(db)
    valuation = ValuationStore(db)
    if valuation_fetch is None:
        def valuation_fetch(today):
            return fetch_valuation(today, universe)
    ema_alerts = EmaAlertManager(service, db)
    broadcaster = Broadcaster(make_row_builder(service), now_str=lambda: now_ist().strftime("%H:%M:%S"),
                              on_flush=ema_alerts.evaluate)
    kite_kwargs = dict(kite_kwargs or {})
    # Production LiveFeed runs start()/stop() on one long-lived reactor thread (see web/reactor_thread.py).
    # Tests pass their own feed_factory and never start the reactor; FakeFeed is not wrapped.
    kite_kwargs.setdefault("feed_factory", functools.partial(ReactorFeed, LiveFeed))
    kite = KiteSessionManager(settings, db, service, broadcaster, settings.fernet(), **kite_kwargs)
    alerts = Alerts(settings.alert_sns_topic_arn, settings.aws_region)
    nav_cache = settings.data_dir / "nav_cache"
    jobs = Jobs(service, kite, auth, alerts, amfi_fetch=lambda code: fetch_nav_bars(code, nav_cache),
                on_data_changed=broadcaster.mark_all, valuation=valuation, valuation_fetch=valuation_fetch)
    ctx = AppState(settings, universe, service, db, auth, funds, broadcaster, kite, jobs, LoginRateLimiter(),
                   valuation=valuation, valuation_fetch=valuation_fetch, ema_alerts=ema_alerts)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        broadcaster.start(loop)
        kite.attach_loop(loop)
        await asyncio.to_thread(ema_alerts.evaluate)
        try:
            if funds.seed_if_empty(settings.seed_funds_path, universe):
                log.info("Seeded fund data from %s", settings.seed_funds_path)
        except SheetError as e:
            log.error("Seed fund sheet is invalid: %s", e.errors[:3])
        await asyncio.to_thread(_bootstrap_admin, settings, auth, db)
        tasks = [asyncio.create_task(broadcaster.run())]
        if settings.fake_feed:
            kite.start_fake(FakeFeed)
        if start_background:
            tasks.append(asyncio.create_task(jobs.run()))
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.to_thread(kite.stop)
            store.close()
            db.close()

    app = FastAPI(title="NSE Index Screener", lifespan=lifespan,
                  docs_url=None if settings.is_prod else "/docs", redoc_url=None,
                  openapi_url=None if settings.is_prod else "/openapi.json")
    app.state.ctx = ctx

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Something went wrong. Please try again."}, status_code=500)

    app.add_middleware(UploadGuard)
    app.include_router(routes_public.router)
    app.include_router(routes_admin.router)
    app.mount("/static", NoCacheStaticFiles(directory=str(STATIC)), name="static")
    return app
