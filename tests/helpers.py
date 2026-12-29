import hmac
import json
import os
import time
from uuid import uuid4

import httpx

WS = "/internal/v2/tutor"
OWNER = uuid4()
OTHER = uuid4()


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


def auth() -> dict[str, object]:
    return {
        "type": "auth",
        "version": 2,
        "conversation_id": uuid4().hex,
    }


def sign(request: httpx.Request) -> None:
    timestamp, nonce = str(int(time.time())), str(uuid4())
    owner = request.headers["x-user-id"]
    prefix = f"{request.method}\n{request.url.path}\n{timestamp}\n{nonce}\n{owner}\n".encode()
    if tier := request.headers.get("x-model-tier"):
        prefix = f"model-tier-v1\n{tier}\n".encode() + prefix
    signature = hmac.digest(
        os.environ["LLM_HMAC_SECRET"].encode(), prefix + request.read(), "sha256"
    ).hex()
    request.headers.update(
        {"x-timestamp": timestamp, "x-nonce": nonce, "x-signature": signature}
    )


def recording(samples: int = 2, rate: int = 16000) -> bytes:
    import io
    import wave

    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", ""))
        file.writeframes(b"\x01\x02" * samples)
    return out.getvalue()
