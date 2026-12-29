import base64
from datetime import datetime, timedelta
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.internal import VOICE_PATH, WAV_LIMIT
from tests.helpers import WS, auth, recording

HEADERS = {"Content-Type": "audio/wav"}


@pytest.fixture(autouse=True)
def fixed_minute(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = cast(FastAPI, client.app).state.gateway._ledger
    monkeypatch.setattr(ledger, "_clock", lambda: 1800000001)


def test_upload(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETENTION_DAYS", "7")
    r = client.post(VOICE_PATH, content=recording(960000), headers=HEADERS)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.headers["x-prompt-version"] == "voice-v1"
    body = r.json()
    tags = body["retention"]
    assert datetime.fromisoformat(tags["expires_at"]) - datetime.fromisoformat(
        tags["created_at"]
    ) == timedelta(days=7)
    assert body["text"] == "One.Two."
    assert body["sample_rate_hz"] == 24000
    assert base64.b64decode(body["audio"]) == b"One.Two."
    assert client.get("/internal/v1/usage").json()["requests"] == 4


def test_reject_before_dispatch(client: TestClient) -> None:
    for body in (
        b"",
        b"bad",
        recording()[:-1],
        recording(0),
        recording(960001),
        recording(rate=8000),
    ):
        assert client.post(VOICE_PATH, content=body, headers=HEADERS).status_code == 400
    assert client.post(VOICE_PATH, content=recording()).status_code == 415
    assert (
        client.post(
            VOICE_PATH, content=bytes(WAV_LIMIT + 1), headers=HEADERS
        ).status_code
        == 413
    )
    assert client.get("/internal/v1/usage").json()["requests"] == 0


@pytest.mark.parametrize("client", [{"USER_REQUESTS_PER_MINUTE": "1"}], indirect=True)
def test_voice_budget(client: TestClient) -> None:
    r = client.post(VOICE_PATH, content=recording(), headers=HEADERS)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert int(r.headers["retry-after"]) > 0


def test_voice_replay_dates(client: TestClient) -> None:
    setup = auth()
    with client.websocket_connect(WS) as ws:
        ws.send_json(setup)
        ws.receive_json()
        ws.send_json(
            {"type": "voice", "client_message_id": "voice", "audio": "AAAAAA=="}
        )
        events = [ws.receive_json() for _ in range(6)]
    for event in events:
        assert ("retention" in event) == (event["type"] in ("audio", "transcript"))
    with client.websocket_connect(WS) as ws:
        ws.send_json(setup)
        ws.receive_json()
        assert [ws.receive_json() for _ in events] == events


def test_bad_transcription(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def reject(
        self: httpx.MockTransport, request: httpx.Request
    ) -> httpx.Response:
        assert request.url.path == "/v1/audio/transcriptions"
        assert recording() in await request.aread()
        return httpx.Response(200, json={"error": "private detail"})

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", reject)
    response = client.post(VOICE_PATH, content=recording(), headers=HEADERS)
    assert response.status_code == 502
    assert response.json()["code"] == "upstream_unavailable"
    assert "private detail" not in response.text
