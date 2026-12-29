import os
import re
from contextvars import ContextVar
from uuid import uuid4

import httpx
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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

        async def respond(message: Message) -> None:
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
        finally:
            current.reset(token)
