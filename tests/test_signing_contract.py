"""Wire contract with website_backend/src/clients/services.ts sign()."""

import hmac
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import internal

NOW = 1800000000
JOBS = "/internal/v1/grading"
SOCKET = "/internal/v2/tutor"
BODY = '{"script":"π ≈ 3.14"}'


def signed(
    owner: str, method: str, path: str, body: str = "", offset: int = 0
) -> dict[str, str]:
    timestamp = str(NOW + offset)
    nonce = str(uuid4())
    wire = "\n".join([method, path, timestamp, nonce, owner, body])  # noqa: FLY002 -- mirror backend array.join
    return {
        "x-user-id": owner,
        "x-timestamp": timestamp,
        "x-nonce": nonce,
        "x-signature": hmac.new(
            os.environ["LLM_HMAC_SECRET"].encode(), wire.encode(), "sha256"
        ).hexdigest(),
    }


@pytest.fixture
def unsigned(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(internal, "time", SimpleNamespace(time=lambda: NOW))
    client.event_hooks["request"].clear()
    client.headers.clear()
    return client


def test_backend_grading(unsigned: TestClient) -> None:
    owner = str(uuid4())
    headers = {
        **signed(owner, "POST", JOBS, BODY, -60),
        "content-type": "application/json",
        "idempotency-key": str(uuid4()),
        "x-request-id": str(uuid4()),
    }
    for field in ("x-user-id", "x-timestamp", "x-nonce", "x-signature"):
        missing = {k: v for k, v in headers.items() if k != field}
        assert unsigned.post(JOBS, content=BODY, headers=missing).status_code == 401
        duplicate = [*headers.items(), (field, headers[field])]
        assert unsigned.post(JOBS, content=BODY, headers=duplicate).status_code == 401
    assert unsigned.post(JOBS, content=BODY + "\n", headers=headers).status_code == 401
    response = unsigned.post(JOBS, content=BODY, headers=headers)
    assert response.status_code == 202
    assert unsigned.post(JOBS, content=BODY, headers=headers).status_code == 401

    path = f"{JOBS}/{response.json()['id']}"
    for offset, expected in [(-61, 401), (61, 401), (60, 200)]:
        poll = signed(owner, "GET", path, offset=offset)
        assert unsigned.get(path + "?poll=1", headers=poll).status_code == expected


def test_backend_upgrade(unsigned: TestClient) -> None:
    headers = signed(str(uuid4()), "GET", SOCKET)
    with unsigned.websocket_connect(SOCKET, headers=headers) as ws:
        ws.send_json({"type": "auth", "version": 2, "conversation_id": str(uuid4())})
        assert ws.receive_json()["type"] == "ready"
    with (
        pytest.raises(WebSocketDisconnect) as error,
        unsigned.websocket_connect(SOCKET, headers=headers),
    ):
        pytest.fail("replayed upgrade")
    assert error.value.code == 1008
