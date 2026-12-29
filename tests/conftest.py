from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from app.cache import Cache
from app.gateway import Gateway
from app.main import create_app
from app.tracing import outgoing
from tests.helpers import OWNER, provider, sign


@pytest.fixture(scope="module")
def postgres() -> Iterator[str]:
    with PostgresContainer(
        "postgres:17-alpine", password=uuid4().hex, driver=None
    ) as pg:
        dsn = pg.get_connection_url()
        with psycopg.connect(dsn) as db:
            db.execute(Path("app/schema.sql").read_text())
        yield dsn


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer("redis:7-alpine") as server:
        yield f"redis://{server.get_container_host_ip()}:{server.get_exposed_port(6379)}"


@pytest.fixture
def client(
    request: pytest.FixtureRequest,
    postgres: str,
    redis_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    # Workers claim the oldest pending job across all owners.
    with psycopg.connect(postgres) as db:
        db.execute("TRUNCATE grading CASCADE")
    monkeypatch.setenv("ORCHESTRATION_DSN", postgres)
    monkeypatch.setenv("LLM_HMAC_SECRET", uuid4().hex)
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    monkeypatch.setenv("DAILY_LIMIT_NANOS", "1000000000")
    monkeypatch.setenv("LEDGER_PATH", str(tmp_path / "usage.sqlite"))
    for key, value in getattr(request, "param", {}).items():
        monkeypatch.setenv(key, value)
    service = create_app(True)
    service.state.enabled = False  # drive each queue step explicitly
    with TestClient(service) as http:
        transport = httpx.AsyncClient(
            transport=httpx.MockTransport(provider), event_hooks={"request": [outgoing]}
        )
        service.state.gateway = Gateway.from_env(transport)
        cache = Cache(redis_url)
        service.state.gateway.cache = cache
        http.headers.update({"X-User-ID": str(OWNER), "Idempotency-Key": uuid4().hex})
        http.event_hooks["request"].append(sign)
        yield http
        assert http.portal
        http.portal.call(cache.redis.aclose)
        http.portal.call(transport.aclose)
