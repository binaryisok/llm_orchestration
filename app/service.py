import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as HTTPError

from app.cache import Cache
from app.gateway import Gateway
from app.tracing import outgoing


async def connect() -> psycopg.AsyncConnection[tuple[Any, ...]]:
    return await psycopg.AsyncConnection.connect(
        os.environ["ORCHESTRATION_DSN"], autocommit=True, connect_timeout=5
    )


async def identity(client: httpx.AsyncClient, authorization: str) -> UUID:
    if (
        not authorization.startswith("Bearer ")
        or not authorization.isascii()
        or not authorization[7:].isprintable()
        or not authorization[7:].strip()
    ):
        raise HTTPException(401)
    try:
        response = await client.get(
            os.environ["BACKEND_URL"].rstrip("/") + "/v1/auth/me",
            headers={"Authorization": authorization},
            timeout=5,
        )
        if response.status_code in (401, 403):
            raise HTTPException(401)
        response.raise_for_status()
        return UUID(str(response.json()["id"]))
    except (ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
        raise HTTPException(503) from exc


def error(request: Request, exc: Exception) -> JSONResponse:
    status = (
        exc.status_code
        if isinstance(exc, HTTPError)
        else 400
        if isinstance(exc, RequestValidationError)
        else 500
    )
    code = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        404: "NOT_FOUND",
        405: "BAD_REQUEST",
        409: "CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        415: "UNSUPPORTED_MEDIA_TYPE",
    }.get(status, "INTERNAL_ERROR")
    return JSONResponse(
        {
            "code": code,
            "message": code.replace("_", " ").capitalize(),
            "details": {},
            "request_id": request.state.request_id,
        },
        status,
        headers={"X-Request-ID": request.state.request_id},
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from app.grading import worker

    if not app.state.enabled:
        yield
        return
    async with await connect() as db, db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(711246)")
        await db.execute(Path(__file__).with_name("schema.sql").read_text())
    async with httpx.AsyncClient(
        timeout=30, event_hooks={"request": [outgoing]}
    ) as client:
        app.state.client = client
        app.state.gateway = Gateway.from_env(client)
        cache = Cache(os.environ["REDIS_URL"])
        app.state.gateway.cache = cache
        async with asyncio.TaskGroup() as group:
            task = group.create_task(worker(app.state.gateway))
            try:
                yield
            finally:
                task.cancel()
                await cache.redis.aclose()
