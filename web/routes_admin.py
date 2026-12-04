"""Admin pages and API. Everything except /admin and /api/admin/login needs a session;
every POST also needs the X-CSRF-Token header."""
import asyncio
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from screener.core.config import now_ist
from web.auth import AuthError, Session
from web.deps import SESSION_COOKIE, client_ip, get_ctx, require_admin, require_csrf
from web.funds import MAX_UPLOAD_BYTES, SheetError, diff_snapshots, parse_sheet
from web.kite_session import KiteLoginError
from web.valuation import MAX_CSV_BYTES, ValuationError, parse_csv

STATIC = Path(__file__).resolve().parent / "static"
UPLOAD_TTL_S = 15 * 60
NOINDEX = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-cache"}
router = APIRouter()


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class TokenBody(BaseModel):
    token: str = Field(min_length=1, max_length=2048)


class CommitBody(BaseModel):
    upload_id: str = Field(max_length=64)


@router.get("/admin", include_in_schema=False)
async def admin_page():
    return FileResponse(STATIC / "admin.html", headers=NOINDEX)


@router.post("/api/admin/login")
def login(body: LoginBody, request: Request, response: Response):
    ctx, ip = get_ctx(request), client_ip(request)
    if not ctx.login_limiter.allow(ip):
        raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute and try again.")
    try:
        s = ctx.auth.login(body.username, body.password, ip, request.headers.get("user-agent", ""))
    except AuthError as e:
        ctx.db.audit("login_fail", body.username[:64], ip)
        raise HTTPException(status_code=401, detail=str(e)) from e
    ctx.db.audit("login_ok", s.username, ip)
    response.set_cookie(SESSION_COOKIE, s.id, max_age=12 * 3600, path="/", secure=True, httponly=True,
                        samesite="lax")
    return {"username": s.username, "csrf": s.csrf}


@router.post("/api/admin/logout")
def logout(request: Request, response: Response, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    ctx.auth.logout(s.id)
    ctx.db.audit("logout", s.username, client_ip(request))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/api/admin/me")
def me(s: Session = Depends(require_admin)):
    return {"username": s.username, "csrf": s.csrf}


@router.get("/api/admin/status")
def admin_status(request: Request, s: Session = Depends(require_admin)):
    ctx = get_ctx(request)
    current = ctx.funds.current()
    return {"kite": ctx.kite.status(), "viewers": ctx.broadcaster.client_count,
            "funds_as_of": current.as_of if current else None, "has_previous_funds": ctx.funds.has_previous(),
            "valuation": ctx.valuation.status()}


@router.post("/api/admin/kite/start")
def kite_start(request: Request, s: Session = Depends(require_csrf)):
    try:
        return {"url": get_ctx(request).kite.start_login(s.admin_id)}
    except KiteLoginError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/admin/kite/callback", include_in_schema=False)
def kite_callback(request: Request, request_token: str = "", state: str = "", status: str = ""):
    ctx, ip = get_ctx(request), client_ip(request)
    s = ctx.auth.get_session(request.cookies.get(SESSION_COOKIE))
    if s is None:
        return RedirectResponse("/admin?kite=error&reason=signed_out", status_code=303)
    if status != "success":
        return RedirectResponse("/admin?kite=error&reason=cancelled", status_code=303)
    try:
        user_id = ctx.kite.complete_login(s.admin_id, request_token[:64], state[:64])
    except KiteLoginError as e:
        ctx.db.audit("kite_connect_rejected", s.username, ip, e.code)
        return RedirectResponse(f"/admin?kite=error&reason={e.code}", status_code=303)
    ctx.db.audit("kite_connect_ok", s.username, ip, user_id)
    return RedirectResponse("/admin?kite=connected", status_code=303)


@router.post("/api/admin/kite/token")
def kite_token(body: TokenBody, request: Request, s: Session = Depends(require_csrf)):
    ctx, ip = get_ctx(request), client_ip(request)
    try:
        user_id = ctx.kite.connect_pasted(body.token)
    except KiteLoginError as e:
        ctx.db.audit("kite_connect_rejected", s.username, ip, e.code)
        raise HTTPException(status_code=400, detail=str(e)) from e
    ctx.db.audit("kite_connect_ok", s.username, ip, f"{user_id} (pasted)")
    return {"ok": True, "kite_user_id": user_id}


@router.get("/api/admin/funds")
def funds(request: Request, s: Session = Depends(require_admin)):
    current = get_ctx(request).funds.current()
    return current.to_payload() if current else {"as_of": None, "indices": {}}


@router.post("/api/admin/funds/preview")
async def funds_preview(request: Request, file: UploadFile = File(...), s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        snap = await asyncio.to_thread(parse_sheet, data, ctx.universe)
    except SheetError as e:
        return JSONResponse({"ok": False, "errors": e.errors}, status_code=422)
    now = time.monotonic()
    for key in [k for k, v in ctx.pending_uploads.items() if now - v[1] > UPLOAD_TTL_S]:
        ctx.pending_uploads.pop(key, None)
    upload_id = secrets.token_urlsafe(16)
    ctx.pending_uploads[upload_id] = (s.admin_id, now, snap)
    return {"ok": True, "upload_id": upload_id, "as_of": snap.as_of, "index_count": len(snap.indices),
            "fund_count": snap.fund_count(), "warnings": snap.warnings,
            "changes": diff_snapshots(ctx.funds.current(), snap)}


@router.post("/api/admin/funds/commit")
def funds_commit(body: CommitBody, request: Request, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    entry = ctx.pending_uploads.pop(body.upload_id, None)
    if entry is None or entry[0] != s.admin_id or time.monotonic() - entry[1] > UPLOAD_TTL_S:
        raise HTTPException(status_code=400, detail="This upload expired - choose the file again")
    snap = entry[2]
    ctx.funds.save(snap, s.username)
    ctx.db.audit("funds_upload", s.username, client_ip(request), f"as of {snap.as_of}")
    return {"ok": True, "as_of": snap.as_of}


@router.post("/api/admin/funds/rollback")
def funds_rollback(request: Request, s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    if not ctx.funds.rollback():
        raise HTTPException(status_code=400, detail="There is no previous version to roll back to")
    as_of = ctx.funds.current().as_of
    ctx.db.audit("funds_rollback", s.username, client_ip(request), f"now as of {as_of}")
    return {"ok": True, "as_of": as_of}


@router.get("/api/admin/audit")
def audit(request: Request, s: Session = Depends(require_admin)):
    return get_ctx(request).db.recent_audit(50)


# ---------- P/E, P/B (NSE daily index closing CSV) ----------
@router.post("/api/admin/valuation/upload")
async def valuation_upload(request: Request, file: UploadFile = File(...), s: Session = Depends(require_csrf)):
    ctx = get_ctx(request)
    data = await file.read(MAX_CSV_BYTES + 1)
    try:
        snap = await asyncio.to_thread(parse_csv, data, ctx.universe, s.username)
    except ValuationError as e:
        return JSONResponse({"ok": False, "errors": e.errors}, status_code=422)
    ctx.valuation.save(snap)
    as_of = snap.as_of.strftime("%d %b %Y")
    ctx.db.audit("valuation_upload", s.username, client_ip(request), f"as of {as_of}, {len(snap.values)} indices")
    return {"ok": True, "as_of": as_of, "count": len(snap.values)}


@router.post("/api/admin/valuation/fetch")
async def valuation_fetch(request: Request, s: Session = Depends(require_csrf)):
    """'Fetch from NSE now' button. Keeps the stored data if NSE has nothing newer."""
    ctx = get_ctx(request)
    try:
        snap = await asyncio.to_thread(ctx.valuation_fetch, now_ist().date())
    except ValuationError as e:
        raise HTTPException(status_code=502, detail=e.errors[0]) from e
    except Exception as e:  # noqa: BLE001 - network trouble / NSE blocking the server
        raise HTTPException(status_code=502, detail="Couldn't download from NSE (it may block this server). "
                                                    "Upload the CSV instead.") from e
    updated = ctx.valuation.save_if_newer(snap)
    if updated:
        ctx.db.audit("valuation_fetch", s.username, client_ip(request), f"as of {snap.as_of:%d %b %Y}")
    return {"ok": True, "updated": updated, **ctx.valuation.status()}
