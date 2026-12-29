import json

import pytest
from fastapi.testclient import TestClient

from app.socket_handler import AUTH_BYTES, FRAME_BYTES
from tests.helpers import OTHER, WS, auth


def test_single_setup_attempt(client: TestClient) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive()["code"] == 1008


def test_setup_bytes(client: TestClient) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_text(json.dumps(auth()).ljust(AUTH_BYTES + 1))
        assert ws.receive()["code"] == 1009


def test_frame_bytes(client: TestClient) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_text(json.dumps(auth()).ljust(AUTH_BYTES))
        assert ws.receive_json()["type"] == "ready"
        ws.send_text('{"type":"ping"}'.ljust(FRAME_BYTES))
        assert ws.receive_json() == {"type": "pong"}
        ws.send_text("π" * (FRAME_BYTES // 2 + 1))
        assert ws.receive()["code"] == 1009


@pytest.mark.parametrize("client", [{"USER_STREAM_LIMIT": "1"}], indirect=True)
def test_stream_limit(client: TestClient) -> None:
    with client.websocket_connect(WS) as first:
        first.send_json(auth())
        assert first.receive_json()["type"] == "ready"
        with client.websocket_connect(WS) as extra:
            assert extra.receive()["code"] == 1013
        with client.websocket_connect(WS, headers={"X-User-ID": str(OTHER)}) as other:
            other.send_json(auth())
            assert other.receive_json()["type"] == "ready"
        assert (
            client.post("/internal/v1/chat", json={"text": "help"}).status_code == 200
        )
    with client.websocket_connect(WS) as replacement:
        replacement.send_json(auth())
        assert replacement.receive_json()["type"] == "ready"
