import asyncio
import hashlib
from contextlib import aclosing
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from psycopg.types.json import Jsonb

from app import prompts
from app.catalog import NoAllowedModel
from app.ledger import BudgetExceeded, Busy
from app.pipeline import (
    Auth,
    Content,
    Event,
    Heartbeat,
    Interrupt,
    Terminal,
    Text,
    Voice,
    generate,
    incoming,
)
from app.retention import voice_retention
from app.service import connect
from app.transport import ProviderError

router = APIRouter()
HEARTBEAT = 20
AUTH_TIMEOUT = 5
AUTH_BYTES = 4096
FRAME_BYTES = 2_600_000


class OversizedFrame(Exception):
    pass


async def receive(ws: WebSocket, limit: int = FRAME_BYTES) -> str:
    packet = await ws.receive()
    if packet["type"] == "websocket.disconnect":
        raise WebSocketDisconnect
    data = packet.get("text")
    if not isinstance(data, str):
        if len(packet.get("bytes") or b"") > limit:
            raise OversizedFrame
        raise HTTPException(400)
    if len(data.encode()) > limit:
        raise OversizedFrame
    if not data:
        raise ValueError
    return data


class Session:
    def __init__(
        self,
        ws: WebSocket,
        db: psycopg.AsyncConnection[tuple[Any, ...]],
        owner: UUID,
        conversation: str,
    ):
        self.ws = ws
        self.db = db
        self.scope = (owner, conversation)
        self.lock = asyncio.Lock()

    async def send(self, **frame: Any) -> None:
        async with self.lock, asyncio.timeout(10):
            await self.ws.send_json(frame)

    async def emit(
        self, message: str, kind: Content | Terminal, data: str = ""
    ) -> None:
        frame = {"type": kind, "client_message_id": message, "data": data}
        async with self.db.transaction():
            if kind in ("done", "error", "interrupted"):
                updated = await self.db.execute(
                    "UPDATE turns SET terminal=true WHERE owner_id=%s AND conversation=%s AND message=%s AND NOT terminal",
                    (*self.scope, message),
                )
                if not updated.rowcount:
                    return
            row = await (
                await self.db.execute(
                    "INSERT INTO events(owner_id,conversation,message,frame) VALUES (%s,%s,%s,%s) RETURNING id,created_at",
                    (*self.scope, message, Jsonb(frame)),
                )
            ).fetchone()
            assert row

        await self.send_event(row[0], row[1], frame)

    async def send_event(
        self, event_id: int, created: datetime, frame: dict[str, Any]
    ) -> None:
        event = Event(event_id=event_id, **frame)
        if event.type in ("audio", "transcript"):
            event.retention = voice_retention(created)
        await self.send(**event.model_dump(exclude_none=True))

    async def resume(self, last: int) -> bool:
        key = f"{self.scope[0]}:{self.scope[1]}"
        locked = await (
            await self.db.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (key,)
            )
        ).fetchone()
        if not locked or not locked[0]:
            await self.ws.close(1013)
            return False
        if (
            last
            and not await (
                await self.db.execute(
                    "SELECT 1 FROM events WHERE owner_id=%s AND conversation=%s AND id=%s",
                    (*self.scope, last),
                )
            ).fetchone()
        ):
            raise ValueError
        await self.send(type="ready", version=2, heartbeat_seconds=HEARTBEAT)
        while True:
            rows = await (
                await self.db.execute(
                    """SELECT id,frame,created_at FROM events WHERE owner_id=%s AND conversation=%s AND id>%s ORDER BY id LIMIT 32""",
                    (*self.scope, last),
                )
            ).fetchall()
            if not rows:
                break
            for event_id, frame, created_at in rows:
                last = event_id
                await self.send_event(last, created_at, frame)
        unfinished = await (
            await self.db.execute(
                "SELECT message FROM turns WHERE owner_id=%s AND conversation=%s AND NOT terminal",
                self.scope,
            )
        ).fetchall()
        for (message,) in unfinished:
            await self.emit(message, "interrupted")
        return True

    async def produce(self, turn: Text | Voice) -> None:
        message = turn.client_message_id
        owner, conversation = self.scope
        key = hashlib.sha256(f"{owner}/{conversation}/{message}".encode()).hexdigest()
        try:
            routes = (
                ("tutor", "transcribe", "speak")
                if isinstance(turn, Voice)
                else ("tutor",)
            )
            gateway = self.ws.app.state.gateway.for_tier(self.ws.state.tier, *routes)
            async with (
                asyncio.timeout(180),
                aclosing(generate(gateway, str(owner), key, turn)) as stream,
            ):
                async for kind, data in stream:
                    await self.emit(message, kind, data)
        except NoAllowedModel:
            await self.emit(message, "error", "no_allowed_model")
        except ProviderError as exc:
            await self.emit(message, "error", exc.code)
        except TimeoutError:
            await self.emit(message, "error", "upstream_timeout")
        except BudgetExceeded:
            await self.emit(message, "error", "rate_limited")
        except asyncio.CancelledError:
            raise
        except (WebSocketDisconnect, RuntimeError, psycopg.Error):
            raise
        except Exception:  # noqa: BLE001 -- sanitize provider failures at socket boundary
            await self.emit(message, "error", "generation_failed")
        else:
            await self.emit(message, "done")

    async def run(self) -> None:
        active: asyncio.Task[None] | None = None
        current = ""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HEARTBEAT
        awaiting = False
        async with asyncio.TaskGroup() as group:
            try:
                while True:
                    if loop.time() >= deadline:
                        if awaiting:
                            raise TimeoutError
                        await self.send(type="ping")
                        awaiting = True
                        deadline = loop.time() + HEARTBEAT
                    try:
                        async with asyncio.timeout_at(deadline):
                            frame = incoming.validate_json(await receive(self.ws))
                    except TimeoutError:
                        continue
                    if isinstance(frame, Heartbeat):
                        if frame.type == "ping":
                            await self.send(type="pong")
                        else:
                            awaiting = False
                        continue
                    if self.ws.app.state.drain.stopping:
                        continue
                    message = frame.client_message_id
                    busy = active is not None and not active.done()
                    if isinstance(frame, Interrupt):
                        if active and busy and message == current:
                            active.cancel()
                            await asyncio.gather(active, return_exceptions=True)
                            await self.emit(message, "interrupted")
                        continue
                    digest = hashlib.sha256(
                        frame.model_dump_json().encode()
                    ).hexdigest()
                    cache = self.ws.app.state.gateway.cache
                    cache_key = (
                        f"jee:v1:session:{self.scope[0]}:{self.scope[1]}/{message}"
                    )
                    cached = await cache.get(cache_key) if cache else None
                    previous = (
                        (cached,)
                        if cached
                        else await (
                            await self.db.execute(
                                "SELECT digest FROM turns WHERE owner_id=%s AND conversation=%s AND message=%s",
                                (*self.scope, message),
                            )
                        ).fetchone()
                    )
                    if previous or busy:
                        reason = (
                            ("duplicate" if previous[0] == digest else "conflict")
                            if previous
                            else "busy"
                        )
                        await self.send(type=reason, client_message_id=message)
                        continue
                    await self.db.execute(
                        "INSERT INTO turns(owner_id,conversation,message,digest) VALUES (%s,%s,%s,%s)",
                        (*self.scope, message, digest),
                    )
                    if cache:
                        await cache.put(cache_key, digest)
                    current = message
                    active = group.create_task(self.produce(frame))
            finally:
                if active:
                    active.cancel()
                    if current and self.ws.app.state.drain.stopping:
                        await asyncio.gather(active, return_exceptions=True)
                        await self.emit(current, "interrupted")


@router.websocket("/internal/v2/tutor")
async def socket(ws: WebSocket) -> None:
    await ws.accept(
        headers=[
            (b"x-prompt-version", prompts.TUTOR.version.encode()),
            (b"x-voice-prompt-version", prompts.VOICE.version.encode()),
        ]
    )
    try:
        owner = ws.state.owner
        with ws.app.state.gateway.stream_slot(str(owner)):
            # HMAC already verified. Exactly one setup frame, no pings or retries.
            async with asyncio.timeout(AUTH_TIMEOUT):
                auth = Auth.model_validate_json(await receive(ws, AUTH_BYTES))
            async with await connect() as db:
                session = Session(ws, db, owner, auth.conversation_id)
                if await session.resume(auth.last_event_id):
                    await session.run()
    except* OversizedFrame:
        await ws.close(1009)
    except* Busy:
        await ws.close(1013)
    except* WebSocketDisconnect:
        pass
    except* (ValueError, TimeoutError, HTTPException):
        await ws.close(1008)
    except* (psycopg.Error, RuntimeError):
        await ws.close(1011)
