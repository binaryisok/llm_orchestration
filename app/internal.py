import hmac
import os
import re
import time
from uuid import UUID

from fastapi import HTTPException, Request, WebSocket
from redis.exceptions import RedisError
from starlette._utils import get_route_path
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.service import error

SKEW = 60
VOICE_PATH = "/internal/v1/voice"
WAV_LIMIT = 1_920_000 + 4096


async def verify(conn: HTTPConnection, method: str, body: bytes) -> None:
    secret = os.getenv("LLM_HMAC_SECRET")
    headers = conn.headers
    tier = headers.get("x-model-tier")
    fields = ("x-timestamp", "x-nonce", "x-signature", "x-user-id")
    if (
        "authorization" in headers
        or len(headers.getlist("x-model-tier")) > 1
        or (tier is not None and not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", tier))
        or not secret
        or any(len(headers.getlist(k)) != 1 for k in fields)
    ):
        raise HTTPException(401)
    timestamp, nonce, signature, owner = (headers[k] for k in fields)
    try:
        valid = (
            timestamp.isascii()
            and timestamp.isdecimal()
            and len(timestamp) <= 12
            and abs(time.time() - int(timestamp)) <= SKEW
            and str(UUID(nonce)) == nonce
            and str(UUID(owner)) == owner
        )
    except ValueError:
        valid = False
    if not valid or not signature.isascii():
        raise HTTPException(401)
    prefix = "\n".join(
        (method, get_route_path(conn.scope), timestamp, nonce, owner, "")
    ).encode()
    if tier is not None:
        prefix = f"model-tier-v1\n{tier}\n".encode() + prefix
    expected = hmac.digest(secret.encode(), prefix + body, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401)
    try:
        redis = conn.app.state.gateway.cache.redis
        if not await redis.set("jee:v1:nonce:" + nonce, "1", nx=True, ex=2 * SKEW + 1):
            raise HTTPException(401)
        conn.state.tier = tier
        conn.state.owner = UUID(owner)
    except RedisError as exc:
        raise HTTPException(503) from exc


class InternalAuth:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not get_route_path(
            scope
        ).startswith("/internal/"):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            ws = WebSocket(scope, receive, send)
            try:
                await verify(ws, "GET", b"")
            except HTTPException:
                return await ws.close(1008)
            return await self.app(scope, receive, send)

        request = Request(scope, receive)
        limit = WAV_LIMIT if get_route_path(scope) == VOICE_PATH else 131072
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413)
                body.extend(chunk)
            await verify(request, request.method, bytes(body))
        except HTTPException as exc:
            return await error(request, exc)(scope, receive, send)

        pending = True

        async def replay() -> Message:
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(body)}
            return await receive()

        await self.app(scope, replay, send)
