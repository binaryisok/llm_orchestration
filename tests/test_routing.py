import json
from typing import cast
from uuid import uuid4

import httpx
import jsonschema
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import grading, prompts
from app.catalog import NoAllowedModel, load_config
from app.gateway import Gateway
from tests.helpers import WS, auth, provider, recording

CHAT = "/internal/v1/chat"
JOBS = "/internal/v1/grading"
HEADER = "X-Model-Tier"


def test_candidate_order(monkeypatch: pytest.MonkeyPatch) -> None:
    models, routing = load_config()
    advanced = models["advanced_tutor"]
    base = models["tutor"]
    monkeypatch.setenv(base.api_key_env, uuid4().hex)
    monkeypatch.delenv(advanced.api_key_env, raising=False)
    assert routing.select(models, "pro", "tutor") == base
    monkeypatch.setenv(advanced.api_key_env, uuid4().hex)
    assert routing.select(models, "plus", "tutor") == advanced
    assert routing.select(models, "plus", "grading") == models["grading"]
    assert routing.select(models, None, "tutor") == base
    monkeypatch.delenv(base.api_key_env)
    with pytest.raises(NoAllowedModel):
        routing.select(models, "free", "tutor")
    routing.tiers["pro"]["grading"] = []
    with pytest.raises(NoAllowedModel):
        routing.select(models, "pro", "grading")


def test_signed_routing(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    gateway: Gateway = cast(FastAPI, client.app).state.gateway
    models, _ = load_config()
    monkeypatch.setenv(models["advanced_tutor"].api_key_env, uuid4().hex)
    sent = []

    def capture(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content)["model"])
        return provider(req)

    monkeypatch.setattr(gateway._client, "_transport", httpx.MockTransport(capture))
    assert (
        client.post(CHAT, headers={HEADER: "plus"}, json={"text": "help"}).status_code
        == 200
    )
    assert client.post(CHAT, json={"text": "help"}).status_code == 200
    with client.websocket_connect(WS, headers={HEADER: "pro"}) as ws:
        ws.send_json(auth())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "help", "client_message_id": "a"})
        assert [ws.receive_json()["type"] for _ in range(3)] == [
            "delta",
            "delta",
            "done",
        ]
    assert (
        client.post(JOBS, headers={HEADER: "pro"}, json={"script": "2"}).status_code
        == 202
    )
    assert (
        client.post(JOBS, headers={HEADER: "free"}, json={"script": "2"}).status_code
        == 409
    )
    assert client.portal
    for _ in prompts.PHASES:
        assert client.portal.call(grading.step, gateway)
    assert sent == [
        models[key].name
        for key in [
            "advanced_tutor",
            "tutor",
            "advanced_tutor",
            *(["advanced_grading"] * 4),
        ]
    ]


def test_denial(client: TestClient) -> None:
    service = cast(FastAPI, client.app)
    gateway: Gateway = service.state.gateway
    denied = {HEADER: "unlisted"}
    reply = client.post(CHAT, headers=denied, json={"text": "help"})
    assert reply.status_code == 403
    assert reply.json()["code"] == "no_allowed_model"
    spec = service.openapi()["paths"][CHAT]["post"]
    jsonschema.validate(
        reply.json(), spec["responses"]["403"]["content"]["application/json"]["schema"]
    )
    assert client.post(JOBS, headers=denied, json={"script": "help"}).status_code == 403
    gateway.routing.tiers["free"]["speak"] = []
    assert (
        client.post(
            "/internal/v1/voice",
            content=recording(),
            headers={"Content-Type": "audio/wav"},
        ).status_code
        == 403
    )
    with client.websocket_connect(WS, headers=denied) as ws:
        ws.send_json(auth())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "help", "client_message_id": "a"})
        event = ws.receive_json()
        assert (event["type"], event["data"]) == ("error", "no_allowed_model")
    assert gateway.usage(client.headers["x-user-id"]).requests == 0


@pytest.mark.parametrize(
    "original,replacement", [(None, "pro"), ("free", "pro"), ("pro", None)]
)
def test_tampering(
    client: TestClient, original: str | None, replacement: str | None
) -> None:
    def change(req: httpx.Request) -> None:
        if replacement is None:
            del req.headers[HEADER]
        else:
            req.headers[HEADER] = replacement

    client.event_hooks["request"].append(change)
    headers = {HEADER: original} if original else {}
    assert client.post(CHAT, headers=headers, json={"text": "help"}).status_code == 401


def test_no_fallback_after_dispatch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway: Gateway = cast(FastAPI, client.app).state.gateway
    models, _ = load_config()
    advanced = models["advanced_tutor"]
    monkeypatch.setenv(advanced.api_key_env, uuid4().hex)
    sent = []

    def reject(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content)["model"])
        return httpx.Response(400)

    monkeypatch.setattr(gateway._client, "_transport", httpx.MockTransport(reject))
    reply = client.post(CHAT, headers={HEADER: "plus"}, json={"text": "help"})
    assert reply.status_code == 502
    assert sent == [advanced.name]
    assert gateway._ledger.spent(client.headers["x-user-id"]) == (
        advanced.input_nanos * advanced.max_input_tokens
        + advanced.output_nanos * advanced.max_output_tokens
    )


def test_prompt_versions(client: TestClient) -> None:
    assert prompts.VOICE.render("help") != prompts.tutor("help")
    assert (
        client.post(CHAT, json={"text": "help"}).headers["x-prompt-version"]
        == "tutor-v1"
    )
    with client.websocket_connect(WS) as ws:
        headers = dict(cast(list[tuple[bytes, bytes]], ws.extra_headers))
        assert headers[b"x-prompt-version"] == b"tutor-v1"
        assert headers[b"x-voice-prompt-version"] == b"voice-v1"
        ws.send_json(auth())
        assert ws.receive_json()["type"] == "ready"
    job = client.post(JOBS, json={"script": "2"})
    assert job.headers["x-prompt-version"] == "grading-v1"
    assert (
        client.get(JOBS + "/" + job.json()["id"]).headers["x-prompt-version"]
        == "grading-v1"
    )
    for path in (CHAT, JOBS, JOBS + "/{id}", "/internal/v1/voice"):
        operation = cast(FastAPI, client.app).openapi()["paths"][path]
        response = next(iter(operation.values()))["responses"][
            "202" if path == JOBS else "200"
        ]
        assert "X-Prompt-Version" in response["headers"]
