"""Public pages, data API and the viewer WebSocket."""
import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from screener.core.config import today_ist
from web.broadcaster import CLOSE
from web.deps import get_ctx
from web.export import export_returns
from web.funds import public_tri_payload
from web.triggers import build_triggers_snapshot

STATIC = Path(__file__).resolve().parent / "static"
router = APIRouter()
MAX_WS_CLIENTS = 3000  # hard cap on viewer sockets; uvicorn --ws-max-size bounds each inbound frame


@router.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/healthz")
async def healthz():
    return {"ok": True}


@router.get("/api/rows")
async def rows(request: Request):
    return JSONResponse(get_ctx(request).broadcaster.snapshot())


@router.get("/api/tri")
async def tri_rows(request: Request):
    ctx = get_ctx(request)
    return JSONResponse(public_tri_payload(ctx.funds.current(), ctx.universe))


@router.get("/api/export")
async def export_data(
    request: Request,
    format: str = Query("csv"),
    mode: str = Query("pri"),
    tab: str = Query("All"),
    tri_category: str = Query("All Categories"),
    q: str = Query("", max_length=200),
    sort: str = Query("1Y", max_length=32),
    asc: bool = Query(False),
):
    ctx = get_ctx(request)
    pri_rows = ctx.broadcaster.snapshot()
    tri_payload = public_tri_payload(ctx.funds.current(), ctx.universe)
    try:
        body, media_type, filename = await asyncio.to_thread(
            export_returns,
            pri_rows,
            tri_payload,
            fmt=format,
            mode=mode,
            tab=tab,
            tri_category=tri_category,
            q=q,
            sort=sort,
            asc=asc,
            as_date=today_ist(),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return Response(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/history")
async def history(request: Request, id: str):
    ctx = get_ctx(request)
    try:
        # SQLite read of up to 15Y of bars: keep it off the event loop.
        return JSONResponse(await asyncio.to_thread(ctx.service.history, id, today_ist()))
    except KeyError as e:
        raise HTTPException(status_code=404, detail="Unknown index") from e


@router.get("/api/valuation")
async def valuation(request: Request, id: str):
    """P/E, P/B and dividend yield of one index (side panel)."""
    ctx = get_ctx(request)
    if id not in {i.id for i in ctx.universe}:
        raise HTTPException(status_code=404, detail="Unknown index")
    return JSONResponse(ctx.valuation.for_index(id), headers={"Cache-Control": "no-cache"})


@router.get("/api/status")
async def status(request: Request):
    return get_ctx(request).broadcaster.status


@router.get("/api/alerts")
async def ema_alerts(request: Request, limit: int = Query(50, ge=1, le=200)):
    """Recent Weekly 50/200 EMA touch alerts."""
    ctx = get_ctx(request)
    if ctx.ema_alerts is None:
        return JSONResponse({"alerts": [], "week_key": None, "tolerance": None})
    alerts = await asyncio.to_thread(ctx.ema_alerts.recent, limit)
    return JSONResponse(
        {
            "alerts": alerts,
            "week_key": ctx.ema_alerts.current_week_key(),
            "tolerance": ctx.ema_alerts.tolerance,
        },
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/triggers")
async def triggers(request: Request):
    """Unified index triggers: 50W/200W EMA, ATH, 12M H/L, 2Y Low, and -10%/-20% from ATH."""
    ctx = get_ctx(request)
    payload = await asyncio.to_thread(build_triggers_snapshot, ctx.service, ctx.ema_alerts)
    return JSONResponse(payload, headers={"Cache-Control": "no-cache"})


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    ctx = ws.app.state.ctx
    if ctx.settings.is_prod and ws.headers.get("origin") != ctx.settings.public_origin:
        await ws.close(code=1008)
        return
    bc = ctx.broadcaster
    if bc.client_count >= MAX_WS_CLIENTS:
        await ws.close(code=1013)  # try again later
        return
    await ws.accept()
    client = bc.register()

    async def pump():
        try:
            await ws.send_json(bc.status)
            while True:
                msg = await client.queue.get()
                if msg is CLOSE:
                    await ws.close(code=1013)
                    return
                await ws.send_json(msg)
        except Exception:  # noqa: BLE001 - socket gone; the finally block cleans up
            return

    async def receive():
        try:
            while True:
                await ws.receive_text()  # inbound text is ignored; only disconnects matter
        except (WebSocketDisconnect, RuntimeError):
            return

    tasks = {asyncio.create_task(pump()), asyncio.create_task(receive())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:  # handler itself cancelled mid-cleanup; it is ending anyway
            pass
        finally:
            bc.unregister(client)
