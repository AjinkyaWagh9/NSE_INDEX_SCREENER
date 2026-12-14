"""Shared app state and FastAPI dependencies."""
from dataclasses import dataclass, field

from fastapi import HTTPException, Request

from web.auth import AuthService, Session

SESSION_COOKIE = "__Host-sid"


@dataclass
class AppState:
    settings: object
    universe: list
    service: object
    db: object
    auth: AuthService
    funds: object
    broadcaster: object
    kite: object
    jobs: object
    login_limiter: object
    pending_uploads: dict = field(default_factory=dict)
    valuation: object = None          # web.valuation.ValuationStore
    valuation_fetch: object = None    # callable(today) -> ValuationSnapshot
    ema_alerts: object = None         # web.ema_alerts.EmaAlertManager


def get_ctx(request: Request) -> AppState:
    return request.app.state.ctx


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def require_admin(request: Request) -> Session:
    session = get_ctx(request).auth.get_session(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise HTTPException(status_code=401, detail="Please sign in")
    return session


def require_csrf(request: Request) -> Session:
    session = require_admin(request)
    if not AuthService.check_csrf(session, request.headers.get("X-CSRF-Token")):
        raise HTTPException(status_code=403, detail="Security check failed - reload the page and try again")
    return session
