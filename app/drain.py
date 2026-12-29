import asyncio
from typing import Any

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.service import error


class Drain:
    def __init__(self) -> None:
        self.stopping = False
        self.sockets: set[asyncio.Task[Any]] = set()

    async def close_sockets(self) -> None:
        if self.sockets:
            for task in self.sockets:
                task.cancel()
            await asyncio.wait(self.sockets, timeout=3)


class Admission:
    def __init__(self, app: ASGIApp, drain: Drain):
        self.app = app
        self.drain = drain

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.drain.stopping:
            response = error(Request(scope), HTTPException(503))
            return await response(scope, receive, send)
        if scope["type"] != "websocket":
            return await self.app(scope, receive, send)
        task = asyncio.current_task()
        assert task
        if not self.drain.stopping:
            self.drain.sockets.add(task)
            try:
                return await self.app(scope, receive, send)
            except asyncio.CancelledError:
                if not self.drain.stopping:
                    raise
            finally:
                self.drain.sockets.discard(task)
        await send(
            {"type": "websocket.close", "code": 1012, "reason": "Service restarting"}
        )
