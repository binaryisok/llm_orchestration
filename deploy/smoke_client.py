"""Run inside the disposable orchestration image against its listening port."""

import base64
import hmac
import io
import os
import time
import uuid
import wave
from datetime import datetime

import httpx


def sign(request: httpx.Request) -> None:
    stamp, nonce = str(int(time.time())), str(uuid.uuid4())
    owner = request.headers["x-user-id"]
    prefix = f"{request.method}\n{request.url.path}\n{stamp}\n{nonce}\n{owner}\n"
    signature = hmac.digest(
        os.environ["LLM_HMAC_SECRET"].encode(),
        prefix.encode() + request.read(),
        "sha256",
    ).hex()
    request.headers.update(
        {"X-Timestamp": stamp, "X-Nonce": nonce, "X-Signature": signature}
    )


with httpx.Client(
    base_url="http://localhost:8000/internal/v1/",
    headers={"X-User-ID": str(uuid.uuid4())},
    event_hooks={"request": [sign]},
    timeout=15,
) as client:
    chat = client.post(
        "chat", json={"text": "What is 2+2?"}, headers={"X-Request-ID": "smoke-chat"}
    )
    assert chat.raise_for_status().json() == {"text": "smoke-chat2+2 = 4"}
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))
    voice = client.post(
        "voice",
        content=buf.getvalue(),
        headers={"Content-Type": "audio/wav", "X-Request-ID": "smoke-voice"},
    )
    reply = voice.raise_for_status().json()
    assert reply["transcript"] == "What is 2+2?"
    assert reply["text"] == "smoke-voice2+2 = 4"
    assert base64.b64decode(reply["audio"]) == b"\x01\x02" * 240
    tags = reply["retention"]
    assert datetime.fromisoformat(tags["expires_at"]) > datetime.fromisoformat(
        tags["created_at"]
    )
    usage = client.get("usage").raise_for_status().json()
    assert usage["request_limit"] > 0 and usage["tokens"] <= usage["token_limit"]
    job = (
        client.post(
            "grading",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"script": "Q1: 2+2 = 4"},
        )
        .raise_for_status()
        .json()
    )
    for _ in range(60):
        result = client.get("grading/" + job["id"]).raise_for_status().json()
        if result["status"] in ("failed", "succeeded"):
            break
        time.sleep(0.25)
    assert result["status"] == "succeeded" and result["result"] == "1/1 correct"
    print("Signed chat, voice, usage and grading passed")
