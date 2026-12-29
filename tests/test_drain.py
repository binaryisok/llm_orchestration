import json
import os
import socket
import subprocess
import sys
import time

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from websockets.exceptions import ConnectionClosedError
from websockets.sync.client import connect

from app.main import create_app
from tests.helpers import OWNER, WS, auth, sign


def test_reject_during_drain() -> None:
    service = create_app()
    service.state.drain.stopping = True
    with TestClient(service) as http:
        result = http.get("/v1/health")
        assert result.status_code == 503
        assert result.json()["code"] == "service_unavailable"


def test_sigterm_mid_stream(client: TestClient, postgres: str) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = """
import asyncio
from app import provider, server
async def slow(*args):
    yield 'started'
    await asyncio.sleep(60)
provider.stream = slow
server.run()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", command],
        env={**os.environ, "PORT": str(port), "ENABLE_PRIVATE_ROUTES": "1"},
    )
    try:
        for _ in range(150):
            assert process.poll() is None
            try:
                with socket.create_connection(("127.0.0.1", port)):
                    break
            except OSError:
                time.sleep(0.05)
        url = f"ws://127.0.0.1:{port}{WS}"
        req = httpx.Request("GET", url, headers={"X-User-ID": str(OWNER)})
        sign(req)
        del req.headers["host"]
        login = auth()
        with connect(url, additional_headers=dict(req.headers)) as ws:
            ws.send(json.dumps(login))
            assert json.loads(ws.recv(5))["type"] == "ready"
            ws.send(
                json.dumps({"type": "text", "text": "help", "client_message_id": "a"})
            )
            assert json.loads(ws.recv(5))["type"] == "delta"
            process.terminate()
            assert json.loads(ws.recv(5))["type"] == "interrupted"
            with pytest.raises(ConnectionClosedError):
                ws.recv(5)
            assert ws.close_code == 1012
            assert ws.close_reason == "Service restarting"
        assert process.wait(timeout=10) == 0
        with psycopg.connect(postgres) as db:
            assert db.execute(
                "SELECT terminal FROM turns WHERE conversation=%s",
                (login["conversation_id"],),
            ).fetchone() == (True,)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
