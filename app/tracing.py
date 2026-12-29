import logging
import os
import re
import sys
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

import httpx
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import metrics

access = logging.getLogger("orchestration.access")
access.setLevel(logging.INFO)
access.propagate = False
handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
access.addHandler(handler)

provider = TracerProvider()
if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or os.getenv(
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
):
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
tracer = provider.get_tracer("orchestration")
propagation = TraceContextTextMapPropagator()
current: ContextVar[str] = ContextVar("request_id", default="")


async def outgoing(request: httpx.Request) -> None:
    if current.get():
        request.headers["x-request-id"] = current.get()
    propagation.inject(request.headers)


class Tracing:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        rid = headers.get("x-request-id", "")
        if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", rid):
            rid = str(uuid4())
        scope.setdefault("state", {})["request_id"] = rid
        token = current.set(rid)

        outcome = "incomplete"
        started = perf_counter()

        async def respond(message: Message) -> None:
            nonlocal outcome
            if message["type"] == "http.response.start":
                outcome = str(message["status"])
                if message["status"] < 300 and (
                    version := scope["state"].get("prompt_version")
                ):
                    MutableHeaders(scope=message)["x-prompt-version"] = version
            elif message["type"] == "websocket.accept":
                outcome = "accepted"
            elif message["type"] == "websocket.close":
                outcome = str(message.get("code", 1000))
            if message["type"] in ("http.response.start", "websocket.accept"):
                MutableHeaders(scope=message)["x-request-id"] = rid
            if message.get("status", 0) >= 500:
                trace.get_current_span().set_status(trace.StatusCode.ERROR)
            await send(message)

        try:
            with tracer.start_as_current_span(
                scope.get("method", "websocket"),
                context=propagation.extract(headers),
                kind=trace.SpanKind.SERVER,
                attributes={"request_id": rid},
                record_exception=False,
            ) as span:
                await self.app(scope, receive, respond)
                if route := scope.get("route"):
                    span.set_attribute("http.route", route.path)
        except Exception:
            outcome = (
                "500"
                if outcome == "incomplete" and scope["type"] == "http"
                else "error"
            )
            raise
        finally:
            current.reset(token)
            if scope.get("path") != "/metrics":
                metrics.requests.labels(scope["type"], outcome).inc()
                metrics.latency.labels(scope["type"]).observe(perf_counter() - started)
            access.info(
                "request_id=%s method=%s route=%s outcome=%s",
                rid,
                scope.get("method", "websocket"),
                getattr(scope.get("route"), "path", "unmatched"),
                outcome,
            )
