import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as HTTPError

from app.cache import Cache
from app.catalog import NoAllowedModel
from app.gateway import Gateway
from app.ledger import BudgetExceeded
from app.tracing import outgoing
from app.transport import ERROR_CODES


async def connect() -> psycopg.AsyncConnection[tuple[Any, ...]]:
    return await psycopg.AsyncConnection.connect(
        os.environ["ORCHESTRATION_DSN"], autocommit=True, connect_timeout=5
    )


def error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, NoAllowedModel):
        return JSONResponse(
            {
                "code": "no_allowed_model",
                "message": "No allowed model available for this account tier",
                "details": {},
                "request_id": request.state.request_id,
            },
            403,
        )
    if isinstance(exc, BudgetExceeded):
        return JSONResponse(
            {
                "code": "rate_limited",
                "message": f"Account limit reached ({exc.metric})",
                "details": {"metric": exc.metric},
                "request_id": request.state.request_id,
            },
            429,
            headers={
                "Retry-After": str(exc.retry_after),
                "X-Request-ID": request.state.request_id,
            },
        )
    status = (
        exc.status_code
        if isinstance(exc, HTTPError)
        else 400
        if isinstance(exc, RequestValidationError)
        else 500
    )
    code = {
        **ERROR_CODES,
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
    from app.retention import daily_purge, retention_days

    if not app.state.enabled:
        yield
        return
    async with await connect() as db, db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(711246)")
        await db.execute(Path(__file__).with_name("schema.sql").read_text())
    async with httpx.AsyncClient(
        timeout=30, event_hooks={"request": [outgoing]}
    ) as client:
        app.state.gateway = Gateway.from_env(client)
        cache = Cache(os.environ["REDIS_URL"])
        app.state.gateway.cache = cache
        async with asyncio.TaskGroup() as group:
            task = group.create_task(worker(app.state.gateway, app.state.drain))
            retention = group.create_task(daily_purge(retention_days()))
            try:
                yield
            finally:
                task.cancel()
                retention.cancel()
                await cache.redis.aclose()
