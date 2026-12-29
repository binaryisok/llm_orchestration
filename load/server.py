"""Loopback benchmark only. All outgoing HTTP terminates in MockTransport."""

import os
from uuid import uuid4

import httpx

from app.main import create_app
from app.tracing import outgoing


def fixture(req: httpx.Request) -> httpx.Response:
    if req.url.path == "/v1/auth/me":
        return httpx.Response(
            200, json={"id": req.headers["authorization"].split()[-1]}
        )
    assert req.url.path == "/v1/chat/completions"
    return httpx.Response(
        200,
        text='data: {"choices":[{"delta":{"content":"4"}}]}\n\ndata: {"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":1}}\n\ndata: [DONE]\n\n',
    )


os.environ.update(
    BACKEND_URL="https://example.invalid",
    OPENAI_API_KEY=uuid4().hex,
    DAILY_LIMIT_NANOS=str(10**12),
)
app = create_app(True)
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

from fastapi import FastAPI

from app.service import lifespan


@asynccontextmanager
async def benchmark(service: FastAPI) -> AsyncIterator[None]:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(fixture), event_hooks={"request": [outgoing]}
    )
    with patch("app.service.httpx.AsyncClient", return_value=client):
        async with lifespan(service):
            yield


app.router.lifespan_context = benchmark
