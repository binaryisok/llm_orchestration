import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import pytest
import yaml
from fastapi.testclient import TestClient

from app import transport
from app.catalog import load_catalog
from app.ledger import Ledger
from app.main import create_app
from app.provider import ProviderError, stream
from app.voice import Audio
from tests.helpers import WS, auth


@pytest.mark.parametrize(
    ("status", "expected", "code", "attempts"),
    [
        (401, 502, "upstream_unavailable", 1),
        (429, 503, "service_unavailable", 3),
        (504, 504, "upstream_timeout", 3),
        (200, 502, "upstream_unavailable", 1),
    ],
)
def test_error_contract(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    expected: int,
    code: str,
    attempts: int,
) -> None:
    calls = []

    async def handle(
        self: httpx.MockTransport, request: httpx.Request
    ) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, text="private content")

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", handle)
    monkeypatch.setattr(transport, "uniform", lambda a, b: 0)
    response = client.post("/internal/v1/chat", json={"text": "help"})
    assert response.status_code == expected
    assert len(calls) == attempts
    assert "private content" not in response.text
    assert response.json()["code"] == code
    assert response.json()["request_id"] == response.headers["x-request-id"]
    responses = create_app(True).openapi()["paths"]["/internal/v1/chat"]["post"][
        "responses"
    ]
    jsonschema.validate(
        response.json(),
        responses[str(expected)]["content"]["application/json"]["schema"],
    )
    components = yaml.safe_load(
        Path("tests/contracts/openapi.contract.yaml").read_text()
    )["components"]
    jsonschema.validate(
        response.json(), {**components["schemas"]["Error"], "components": components}
    )
    with client.websocket_connect(WS) as ws:
        ws.send_json(auth())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "client_message_id": "test", "text": "help"})
        event = ws.receive_json()
        assert (event["type"], event["data"]) == ("error", code)
    assert len(calls) == attempts * 2


def test_audio_timeouts_and_jitter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    bounds: list[tuple[float, float]] = []

    def jitter(low: float, high: float) -> float:
        bounds.append((low, high))
        return 0

    monkeypatch.setattr(transport, "uniform", jitter)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"] == {
            "connect": 5,
            "pool": 5,
            "read": 30,
            "write": 15,
        }
        if request.url.path.endswith("speech"):
            raise httpx.ConnectTimeout("private")
        assert b"RIFF" in request.content
        if len(bounds) < 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"text": "help"})

    async def run() -> None:
        ledger = Ledger(tmp_path / "usage", 10**9, requests_per_minute=2)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            audio = Audio(client, ledger, load_catalog())
            assert await audio.transcribe("u", "stt", "AAAAAA==") == "help"
            with pytest.raises(ProviderError) as error:
                await anext(audio.speak("u", "tts", "help"))
            assert error.value.code == "upstream_timeout"
            assert "private" not in str(error.value)
            assert ledger.entry("tts").amount is None

    asyncio.run(run())
    assert bounds == [(0, 0.1), (0, 0.2)] * 2


class Interrupted(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
        raise httpx.ReadTimeout("private")


def test_no_replay_after_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.extensions["timeout"]["read"] == 30
        return httpx.Response(200, stream=Interrupted())

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            events = stream(client, load_catalog()["tutor"], "help")
            assert await anext(events) == "partial"
            with pytest.raises(ProviderError) as error:
                await anext(events)
            assert error.value.status == 504

    asyncio.run(run())
    assert calls == 1


@pytest.mark.parametrize(
    ("slow", "attempts", "code"),
    [(True, 1, "upstream_timeout"), (False, 3, "upstream_unavailable")],
)
def test_local_provider_failure(
    monkeypatch: pytest.MonkeyPatch, slow: bool, attempts: int, code: str
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    assert transport.TIMEOUT.connect == 5 and transport.TIMEOUT.read == 30
    monkeypatch.setattr(transport, "TIMEOUT", httpx.Timeout(2, read=0.25))
    calls = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal calls
        await reader.readuntil(b"\r\n\r\n")
        calls += 1
        if slow:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
        else:
            writer.write(
                b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
            )
        await writer.drain()
        if slow:
            await reader.read()
        writer.close()

    async def run() -> None:
        async with (
            await asyncio.start_server(serve, "127.0.0.1", 0) as server,
            httpx.AsyncClient(trust_env=False) as client,
        ):
            port = server.sockets[0].getsockname()[1]
            model = load_catalog()["tutor"].model_copy(
                update={"endpoint": f"http://127.0.0.1:{port}/chat"}
            )
            with pytest.raises(ProviderError) as error:
                await anext(stream(client, model, "help"))
            assert error.value.code == code
            assert calls == attempts

    asyncio.run(run())
