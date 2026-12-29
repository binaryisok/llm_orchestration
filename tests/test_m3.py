import asyncio
import base64
import json
import os
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import psycopg
import pytest
from fastapi.testclient import TestClient

from app import grading, prompts, socket_handler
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
def postgres() -> Iterator[str]:
    def docker(*args: str) -> str:
        return subprocess.check_output(["docker", *args], text=True).strip()

    container = docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "postgres:17-alpine",
    )
    try:
        port = docker("port", container, "5432/tcp").split(":")[-1]
        dsn = f"postgresql://postgres@127.0.0.1:{port}/postgres"
        for _ in range(150):
            try:
                with psycopg.connect(dsn, connect_timeout=2) as db:
                    db.execute(Path("app/schema.sql").read_text())
                break
            except psycopg.OperationalError:
                time.sleep(0.1)
        else:
            pytest.fail("Postgres startup timeout")
        yield dsn
    finally:
        docker("rm", "-f", container)


def provider(request: httpx.Request) -> httpx.Response:
    if request.headers.get("x-request-id") == "req-42":
        assert request.headers["traceparent"].startswith("00-")
    match request.url.path:
        case "/v1/auth/me":
            user = request.headers["authorization"].split()[-1]
            if user not in (str(OWNER), str(OTHER)):
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={
                    "id": user,
                    "role": "student",
                    "plan": "free",
                    "email": "student@example.org",
                },
            )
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
    postgres: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("ORCHESTRATION_DSN", postgres)
    monkeypatch.setenv("REDIS_URL", "redis://localhost")
    monkeypatch.setenv("BACKEND_URL", "https://backend.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    monkeypatch.setenv("DAILY_LIMIT_NANOS", "1000000000")
    monkeypatch.setenv("LEDGER_PATH", str(tmp_path / "usage.sqlite"))
    service = create_app(True)
    service.state.enabled = False  # drive each queue step explicitly
    with TestClient(service) as http:
        transport = httpx.AsyncClient(
            transport=httpx.MockTransport(provider), event_hooks={"request": [outgoing]}
        )
        service.state.client = transport
        service.state.gateway = Gateway.from_env(transport)
        http.headers.update(
            {"Authorization": f"Bearer {OWNER}", "Idempotency-Key": uuid4().hex}
        )
        yield http
        asyncio.run(transport.aclose())


def auth() -> dict[str, object]:
    return {
        "type": "auth",
        "version": 2,
        "conversation_id": uuid4().hex,
        "token": str(OWNER),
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
    with client.websocket_connect(WS) as ws:
        ws.send_json({**login, "token": str(OTHER)})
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
    assert (
        client.get(url, headers={"Authorization": f"Bearer {OTHER}"}).status_code == 404
    )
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
        jsonschema.validate(denied.json(), SPEC["components"]["schemas"]["ApiError"])
        with ledger.slot(str(OTHER), 1):
            pass
    assert client.post(path, json={"text": "Help"}).status_code == 200
    assert client.post(path, json={}).status_code == 400
