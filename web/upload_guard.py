"""Pure-ASGI guard for the fund upload: reject before Starlette spools a body to disk."""
import asyncio
from http.cookies import SimpleCookie

from web.deps import SESSION_COOKIE

UPLOAD_PATH = "/api/admin/funds/preview"
UPLOAD_BODY_LIMIT = 6 * 1024 * 1024


async def _send_json(send, status: int, detail: str) -> None:
    body = ('{"detail":"%s"}' % detail).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class UploadGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != UPLOAD_PATH:
            return await self.app(scope, receive, send)
        headers = {k.lower(): v for k, v in scope["headers"]}
        jar = SimpleCookie()
        try:
            jar.load(headers.get(b"cookie", b"").decode("latin-1"))
        except Exception:  # noqa: BLE001 - malformed cookie header means no session
            pass
        morsel = jar.get(SESSION_COOKIE)
        auth = scope["app"].state.ctx.auth
        session = await asyncio.to_thread(auth.get_session, morsel.value if morsel else None)
        if session is None:
            return await _send_json(send, 401, "Please sign in")
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = 0
        if declared > UPLOAD_BODY_LIMIT:
            return await _send_json(send, 413, "File is larger than 5 MB")

        seen = 0
        too_big = False
        responded = False

        async def guarded_receive():
            nonlocal seen, too_big
            if too_big:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > UPLOAD_BODY_LIMIT:
                    too_big = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal responded
            if too_big or responded and message["type"] == "http.response.start":
                return
            await send(message)

        await self.app(scope, guarded_receive, guarded_send)
        if too_big:
            await _send_json(send, 413, "File is larger than 5 MB")
