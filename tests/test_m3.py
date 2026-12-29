import asyncio
import base64
import hmac
import json
import os
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jsonschema
import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from redis import Redis
from testcontainers.community.redis import RedisContainer

from app import grading, prompts, socket_handler
from app.cache import Cache
from app.gateway import Gateway
from app.ledger import Ledger
from app.main import app, create_app
from app.tracing import outgoing

WS = "/internal/v2/tutor"
JOBS = "/internal/v1/grading"
SPEC = json.loads(Path("app/contracts/openapi.json").read_text())
OWNER = uuid4()
OTHER = uuid4()


def test_contract() -> None:
    with TestClient(app) as client:
        assert app.openapi()["paths"]["/v1/health"] == SPEC["paths"]["/v1/health"]
        assert set(app.openapi()["paths"]) == {"/v1/health"}
        schema = SPEC["paths"]["/v1/health"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        jsonschema.validate(client.get("/v1/health").json(), schema)
        for response in (client.get(JOBS), client.post("/v1/health")):
            jsonschema.validate(
                response.json(), SPEC["components"]["schemas"]["ApiError"]
            )


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer("redis:7-alpine") as server:
        yield f"redis://{server.get_container_host_ip()}:{server.get_exposed_port(6379)}"


def provider(request: httpx.Request) -> httpx.Response:
    if request.headers.get("x-request-id") == "req-42":
        assert request.headers["traceparent"].startswith("00-")
    match request.url.path:
        case "/v1/audio/transcriptions":
            assert b"RIFF" in request.content
            return httpx.Response(200, json={"text": "Explain gravity"})
        case "/v1/audio/speech":
            text = json.loads(request.content)["input"]
            return httpx.Response(200, content=text.encode())
        case "/v1/chat/completions":
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"One."}}]}\n\ndata: {"choices":[{"delta":{"content":"Two."}}]}\n\ndata: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\ndata: [DONE]\n\n',
            )
    raise AssertionError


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


def auth() -> dict[str, object]:
    return {
        "type": "auth",
        "version": 2,
        "conversation_id": uuid4().hex,
    }


def test_resume(client: TestClient) -> None:
    login = auth()
    turn = {"type": "text", "text": "help", "client_message_id": "a"}
    with client.websocket_connect(WS) as ws:
        ws.send_json(login)
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(turn)
        events = [ws.receive_json() for _ in range(3)]
        assert [e["type"] for e in events] == ["delta", "delta", "done"]
        ws.send_json({**turn, "text": "changed"})
        assert ws.receive_json()["type"] == "conflict"
    login["last_event_id"] = events[0]["event_id"]
    with client.websocket_connect(WS) as ws:
        ws.send_json(login)
        assert ws.receive_json()["type"] == "ready"
        assert [ws.receive_json(), ws.receive_json()] == events[1:]
        ws.send_json(turn)
        assert ws.receive_json()["type"] == "duplicate"
    with client.websocket_connect(WS, headers={"X-User-ID": str(OTHER)}) as ws:
        ws.send_json(login)
        assert ws.receive()["code"] == 1008


def test_protocol(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket_handler, "AUTH_TIMEOUT", 0.1)
    for frame in (
        None,
        {"type": "ping"},
        {**auth(), "token": uuid4().hex},
        {**auth(), "version": 1},
    ):
        with client.websocket_connect(WS) as ws:
            if frame:
                ws.send_json(frame)
            assert ws.receive()["code"] == 1008
    monkeypatch.setattr(socket_handler, "HEARTBEAT", 0.1)
    with client.websocket_connect(WS) as ws:
        ws.send_json(auth())
        ws.receive_json()
        assert ws.receive_json() == {"type": "ping"}
        ws.send_json({"type": "pong"})
        assert ws.receive_json() == {"type": "ping"}
        assert ws.receive()["code"] == 1008


VOICE = {"type": "voice", "client_message_id": "a", "audio": "AAAAAA=="}


def test_voice(client: TestClient) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_json(auth())
        ws.receive_json()
        ws.send_json(VOICE)
        events = [ws.receive_json() for _ in range(6)]
        assert [e["type"] for e in events] == [
            "transcript",
            "delta",
            "audio",
            "delta",
            "audio",
            "done",
        ]
        assert [base64.b64decode(events[i]["data"]) for i in (2, 4)] == [
            b"One.",
            b"Two.",
        ]
        assert (
            Ledger(os.environ["LEDGER_PATH"], 10**9).spent(str(OWNER))
            == 100000 + 8 * 15000 + 10 * 750 + 2 * 4500
        )


def test_interrupt(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stopped = []

    async def slow(self: object, *args: object) -> httpx.Response:
        try:
            await asyncio.sleep(10)
            raise AssertionError
        finally:
            stopped.append(True)

    from app.voice import Audio

    async def speech(self: Audio, *args: object) -> AsyncIterator[str]:
        yield "AAAA"
        await slow(self)

    monkeypatch.setattr(Audio, "speak", speech)
    with client.websocket_connect(WS) as ws:
        ws.send_json(auth())
        ws.receive_json()
        ws.send_json(VOICE)
        for expected in ("transcript", "delta", "audio"):
            assert ws.receive_json()["type"] == expected
        ws.send_json({"type": "interrupt", "client_message_id": "a"})
        assert ws.receive_json()["type"] == "interrupted"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        assert stopped


def test_jobs(client: TestClient, postgres: str) -> None:
    body = {"script": "1+1=2"}
    response = client.post(JOBS, json=body)
    assert response.status_code == 202
    job = response.json()
    url = f"{JOBS}/{job['id']}"
    assert client.post(JOBS, json=body).json() == job
    assert client.post(JOBS, json={"script": "changed"}).status_code == 409
    assert client.get(url, headers={"X-User-ID": str(OTHER)}).status_code == 404
    with psycopg.connect(postgres, autocommit=True) as db:
        with db.transaction():
            db.execute("SELECT id FROM grading FOR UPDATE")
            assert not asyncio.run(grading.step(Gateway.from_env(httpx.AsyncClient())))
        for index, phase in enumerate(prompts.PHASES, 1):

            async def restart() -> bool:
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(provider)
                ) as http:
                    return await grading.step(Gateway.from_env(http))

            assert asyncio.run(restart())
            row = db.execute(
                "SELECT outputs FROM grading WHERE id=%s", (job["id"],)
            ).fetchone()
            assert row and len(row[0]) == index and phase in row[0]
        assert not asyncio.run(restart())
    assert client.get(url).json() == {
        **job,
        "status": "succeeded",
        "result": "One.Two.",
    }


@pytest.mark.parametrize("ambiguous", [True, False])
def test_worker_failure(
    client: TestClient, ambiguous: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = client.post(JOBS, json={"script": "answer"}).json()
    key = f"grade:{job['id']}:locate"
    if ambiguous:
        Ledger(os.environ["LEDGER_PATH"], 10**9).reserve(str(OWNER), key, "test", 1)
    else:
        monkeypatch.setenv("DAILY_LIMIT_NANOS", "0")

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(provider), event_hooks={"request": [outgoing]}
        ) as http:
            gateway = Gateway.from_env(http)
            assert await grading.step(gateway)
            assert not await grading.step(gateway)

    asyncio.run(run())
    assert client.get(f"{JOBS}/{job['id']}").json() == {**job, "status": "failed"}


def test_invalid_frames(client: TestClient) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_json(auth())
        ws.receive_json()
        ws.send_json({**VOICE, "audio": "!!!!"})
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "invalid"})
        assert ws.receive()["code"] == 1008


def test_lifecycle(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    service = create_app(True)
    original = httpx.AsyncClient

    def mock_client(**kwargs: object) -> httpx.AsyncClient:
        return original(
            transport=httpx.MockTransport(provider), event_hooks={"request": [outgoing]}
        )

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    with TestClient(service, headers=client.headers) as http:
        http.event_hooks["request"].append(sign)
        job = http.post(JOBS, json={"script": "answer"}).json()
        for _ in range(100):
            result = http.get(f"{JOBS}/{job['id']}").json()
            if result["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert result["result"] == "One.Two."


def test_chat(client: TestClient) -> None:
    path = "/internal/v1/chat"
    client.headers["x-request-id"] = "req-42"
    response = client.post(path, json={"text": "Help"})
    assert response.json() == {"text": "One.Two."}
    assert response.headers["x-request-id"] == "req-42"
    ledger = Ledger(os.environ["LEDGER_PATH"], 10**9)
    with ledger.slot(str(OWNER), 2), ledger.slot(str(OWNER), 2):
        denied = client.post(path, json={"text": "Help"})
        assert denied.status_code == 429
        assert denied.json()["request_id"] == "req-42"
        assert denied.headers["retry-after"] == "1"
        assert denied.json()["code"] == "rate_limited"
        schema = create_app(True).openapi()["paths"][path]["post"]["responses"]["429"][
            "content"
        ]["application/json"]["schema"]
        jsonschema.validate(denied.json(), schema)
        with ledger.slot(str(OTHER), 1):
            pass
    assert client.post(path, json={"text": "Help"}).status_code == 200
    assert client.post(path, json={}).status_code == 400


class HeldStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
        await asyncio.sleep(10)


def test_text_interrupt_resume(
    client: TestClient, redis_url: str, postgres: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    original = httpx.AsyncClient.send

    async def hold(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(200, request=request, stream=HeldStream())
        return await original(self, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", hold)
    login = auth()
    conversation = login["conversation_id"]
    message = str(uuid4())
    turn = {"type": "text", "text": "help", "client_message_id": message}
    with client.websocket_connect(WS) as ws:
        ws.send_json(login)
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(turn)
        first = ws.receive_json()
        assert first["type"] == "delta" and first["data"] == "partial"
        ws.send_json({"type": "interrupt", "client_message_id": message})
        end = ws.receive_json()
        assert end == {
            "type": "interrupted",
            "client_message_id": message,
            "data": "",
            "event_id": end["event_id"],
        }
        assert end["event_id"] > first["event_id"]

    key = f"jee:v1:session:{OWNER}:{conversation}/{message}"
    with Redis.from_url(redis_url) as redis, psycopg.connect(postgres) as db:
        row = db.execute(
            "SELECT digest,terminal FROM turns WHERE owner_id=%s AND conversation=%s AND message=%s",
            (OWNER, conversation, message),
        ).fetchone()
        assert row and row[1] and redis.get(key) == row[0].encode()
        assert 0 < redis.ttl(key) <= 300
        redis.delete(key)

    with client.websocket_connect(WS) as ws:
        ws.send_json({**login, "last_event_id": first["event_id"]})
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json() == end
        ws.send_json(turn)
        assert ws.receive_json() == {"type": "duplicate", "client_message_id": message}

    ledger = Ledger(os.environ["LEDGER_PATH"], 10**9)
    request_id = hashlib.sha256(
        f"{OWNER}/{conversation}/{message}".encode()
    ).hexdigest()
    entry = ledger.entry(request_id)
    assert entry.amount is None and ledger.spent(str(OWNER)) == entry.reserved > 0


def test_topic_cache(redis_url: str) -> None:
    async def run() -> None:
        cache = Cache(redis_url)
        user = uuid4().hex
        key = cache.key("topic", user, prompts.TUTOR, "question")
        async with cache.redis as redis:
            expected = prompts.tutor("question")
            assert await cache.topic(user, "question") == expected
            assert await redis.get(key) == expected.encode()
            assert 0 < await redis.ttl(key) <= 300
            await redis.set(key, "cached", ex=60)
            assert await cache.topic(user, "question") == "cached"
            assert await cache.topic(str(OTHER), "question") == expected
            await redis.delete(key)
            assert await cache.topic(user, "question") == expected

    asyncio.run(run())


@pytest.mark.parametrize(("script", "answer"), [("2+2 = 3", 4), ("3*5 = 12", 15)])
def test_golden_grading(client: TestClient, script: str, answer: int) -> None:
    from app.catalog import load_catalog
    from app.evals import GOLDEN

    cases = json.loads(GOLDEN.read_text())
    records = {
        row["prompt"]: row
        for phase in prompts.PHASES
        for row in cases[phase]
        if row["input"] == script
    }
    assert len(records) == 4

    def replay(request: httpx.Request) -> httpx.Response:
        row = records.pop(json.loads(request.content)["messages"][0]["content"])
        frames = [
            json.dumps({"choices": [{"delta": {"content": part}}]})
            for part in row["chunks"]
        ]
        frames.extend([json.dumps({"choices": [], "usage": row["usage"]}), "[DONE]"])
        return httpx.Response(
            200, text="".join(f"data: {frame}\n\n" for frame in frames)
        )

    job = client.post(JOBS, json={"script": script}).json()["id"]

    async def grade() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(replay)) as http:
            for _ in range(4):
                assert await grading.step(Gateway.from_env(http))

    asyncio.run(grade())
    assert not records
    result = client.get(f"{JOBS}/{job}").json()
    assert result["status"] == "succeeded"
    assert result["result"] == f"0/1. Correct answer: {answer}"
    model = load_catalog()["grading"]
    ledger = Ledger(os.environ["LEDGER_PATH"], 10**9)
    cost = 100 * model.input_nanos + 15 * model.output_nanos
    for phase in prompts.PHASES:
        entry = ledger.entry(f"grade:{job}:{phase}")
        assert (
            entry.user_id,
            entry.input_tokens,
            entry.output_tokens,
            entry.amount,
        ) == (str(OWNER), 100, 15, cost)
    assert ledger.spent(str(OWNER)) == 4 * cost


def test_backend_contract_coverage(client: TestClient) -> None:
    """Check every service operation, explicitly accounting for private wire differences."""
    upstream = yaml.safe_load(Path("tests/contracts/openapi.contract.yaml").read_text())
    schemas = upstream["components"]["schemas"]
    local = create_app(True).openapi()
    health = "/v1/health"
    chat = "/internal/v1/chat"
    status = JOBS + "/{id}"
    cases = {
        ("get", health): (None, 200),
        ("post", chat): ({"text": "help"}, 200),
        ("post", JOBS): ({"script": "answer"}, 202),
        ("get", status): (None, 200),
    }
    assert {
        (method, path) for path, ops in local["paths"].items() for method in ops
    } == set(cases)
    job_id = ""
    for (method, path), (body, code) in cases.items():
        operation = local["paths"][path][method]
        url = path.replace("{id}", job_id)
        response = client.request(method, url, json=body)
        assert response.status_code == code
        payload = response.json()
        schema = operation["responses"][str(code)]["content"]["application/json"][
            "schema"
        ]
        jsonschema.validate(payload, {**schema, "components": local["components"]})
        if body:
            request_schema = operation["requestBody"]["content"]["application/json"][
                "schema"
            ]
            jsonschema.validate(
                body, {**request_schema, "components": local["components"]}
            )
        if path == health:
            assert upstream["paths"]["/healthz"]["get"]["operationId"] == "getHealth"
            jsonschema.validate(
                payload["status"], schemas["Health"]["properties"]["status"]
            )
            assert payload == {"status": "ok"}
            error = client.post(url)
            assert error.status_code == 405
            expected = "BAD_REQUEST"
        else:
            error = client.request(method, url, json=body, headers={"X-User-ID": ""})
            assert error.status_code == 401
            expected = "UNAUTHORIZED"
            if path == chat:
                text = schemas["WsText"]["properties"]["text"]
                assert body
                jsonschema.validate(body["text"], text)
                jsonschema.validate(payload["text"], text)
                assert payload == {"text": "One.Two."}
            else:
                jsonschema.validate(
                    payload["id"],
                    schemas["Job"]["properties"]["id"],
                    format_checker=jsonschema.FormatChecker(),
                )
                jsonschema.validate(payload["status"], schemas["JobStatus"])
                if path == JOBS:
                    job_id = payload["id"]
                assert payload == {"id": job_id, "kind": "grading", "status": "queued"}
        envelope = error.json()
        assert envelope["request_id"] == error.headers["x-request-id"]
        jsonschema.validate(envelope, SPEC["components"]["schemas"]["ApiError"])
        # Only code vocabulary differs from the public envelope.
        assert envelope["code"] == expected
        public_code = {"BAD_REQUEST": "bad_request", "UNAUTHORIZED": "unauthenticated"}[
            expected
        ]
        jsonschema.validate(
            {**envelope, "code": public_code},
            {**schemas["Error"], "components": upstream["components"]},
        )


def test_internal_auth(client: TestClient) -> None:
    from starlette.websockets import WebSocketDisconnect

    client.event_hooks["request"].clear()
    chat = "/internal/v1/chat"
    assert client.post(chat, json={"text": "help"}).status_code == 401
    assert client.post(JOBS, json={"script": "answer"}).status_code == 401
    assert client.get(f"{JOBS}/{uuid4()}").status_code == 401
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(WS):
        pytest.fail("unsigned upgrade accepted")
    req = client.build_request("POST", chat, json={"text": "help"})
    sign(req)
    for extra in ({"x-user-id": str(OTHER)}, {"authorization": f"Bearer {OTHER}"}):
        assert (
            client.post(
                chat, headers={**req.headers, **extra}, json={"text": "help"}
            ).status_code
            == 401
        )
    assert (
        client.post(chat, headers=req.headers, json={"text": "edit"}).status_code == 401
    )
    assert client.send(req).status_code == 200
    assert client.send(req).status_code == 401


def sign(request: httpx.Request) -> None:
    timestamp, nonce = str(int(time.time())), str(uuid4())
    owner = request.headers["x-user-id"]
    prefix = f"{request.method}\n{request.url.path}\n{timestamp}\n{nonce}\n{owner}\n".encode()
    signature = hmac.digest(
        os.environ["LLM_HMAC_SECRET"].encode(), prefix + request.read(), "sha256"
    ).hex()
    request.headers.update(
        {"x-timestamp": timestamp, "x-nonce": nonce, "x-signature": signature}
    )


@pytest.mark.parametrize(
    ("client", "metric", "maximum"),
    [
        ({"USER_REQUESTS_PER_MINUTE": "0"}, "requests_per_minute", 60),
        ({"USER_TOKENS_PER_MINUTE": "0"}, "tokens_per_minute", 60),
        ({"DAILY_LIMIT_NANOS": "0"}, "daily_nanos", 86400),
    ],
    indirect=["client"],
)
def test_chat_budget(client: TestClient, metric: str, maximum: int) -> None:
    response = client.post("/internal/v1/chat", json={"text": "help"})
    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert response.json()["details"] == {"metric": metric}
    assert 1 <= int(response.headers["retry-after"]) <= maximum
    assert Ledger(os.environ["LEDGER_PATH"], 10**9).spent(str(OWNER)) == 0
