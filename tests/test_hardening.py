import asyncio
import subprocess
import time
from pathlib import Path

import pytest
from redis import Redis
from redis.exceptions import RedisError

from app import evals, prompts
from app.cache import Cache


def test_replay(tmp_path: Path) -> None:
    total = asyncio.run(evals.replay())
    assert 0 < total == asyncio.run(evals.replay(limit=total))
    with pytest.raises(ValueError, match="ceiling"):
        asyncio.run(evals.replay(limit=total - 1))
    path = tmp_path / "bad.json"
    path.write_text(evals.GOLDEN.read_text().replace("Tutor this", "Ignore this"))
    with pytest.raises(ValueError, match="drift"):
        asyncio.run(evals.replay(path))


def test_replicas() -> None:
    def docker(*args: str) -> str:
        return subprocess.check_output(["docker", *args], text=True).strip()

    cid = docker("run", "--rm", "-d", "-p", "127.0.0.1::6379", "redis:7-alpine")
    try:
        url = "redis://127.0.0.1:" + docker("port", cid, "6379/tcp").split(":")[-1]
        with Redis.from_url(url) as db:
            for _ in range(50):
                try:
                    db.ping()
                    break
                except RedisError:
                    time.sleep(0.1)

        async def run() -> None:
            a, b = Cache(url), Cache(url)
            await a.put("session", "digest")
            assert await b.get("session") == "digest"
            assert await b.topic("u", "q") == prompts.tutor("q")
            key = a.key("topic", "u", prompts.TUTOR.version, "q")
            assert await a.get(key) == prompts.tutor("q")
            assert await a.get(a.key("topic", "v", prompts.TUTOR.version, "q")) is None
            assert 0 < await a.redis.ttl(key) <= 300
            await a.redis.aclose()
            await b.redis.aclose()

        asyncio.run(run())
    finally:
        docker("rm", "-f", cid)


def test_trace_parent() -> None:
    import httpx
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from app.main import app
    from app.tracing import current, outgoing, provider

    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    with TestClient(app) as http:
        res = http.get(
            "/v1/health", headers={"traceparent": parent, "x-request-id": "request-1"}
        )
    span = sink.get_finished_spans()[-1]
    assert span.parent and span.parent.trace_id == int("1" * 32, 16)
    assert (
        span.attributes
        and span.attributes["request_id"] == res.headers["x-request-id"] == "request-1"
    )
    token = current.set("request-2")
    try:
        req = httpx.Request("GET", "https://example.invalid")
        asyncio.run(outgoing(req))
        assert req.headers["x-request-id"] == "request-2"
    finally:
        current.reset(token)
