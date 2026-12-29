"""Deterministic HTTPS SSE peer. Only the actual HTTP header supplies the echo."""

import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
calls = []


@app.get("/calls")
def observed():
    return calls


@app.post("/v1/chat/completions")
async def complete(request: Request):
    body = await request.json()
    assert body["stream"]
    rid = request.headers["x-request-id"]
    prompt = body["messages"][0]["content"]
    value = json.loads(prompt.split("\n", 1)[1])
    if isinstance(value, dict):
        prior = value["prior"]
        stages = ["locate", "hunt", "grade", "verify"]
        index = len(prior)
        assert set(prior) == set(stages[:index])
        assert value["script"] == "Q1: 2+2 = 4"
        stage = stages[index]
        chunks = [["Q1: 4"], ["Expected 4"], ["1/1"], ["1/1 correct"]][index]
    else:
        stage = "tutor"
        chunks = [rid, "2+2 = 4"]
    calls.append([stage, rid])

    async def stream():
        for chunk in chunks:
            packet = {"choices": [{"delta": {"content": chunk}}]}
            yield f"data: {json.dumps(packet)}\n\n"
            await asyncio.sleep(
                10 if value == "interrupt me" else 0.4 if stage == "tutor" else 0.05
            )
        yield 'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":12}}\n\ndata: [DONE]\n\n'

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/v1/audio/transcriptions")
async def transcribe(request: Request):
    assert "multipart/form-data" in request.headers["content-type"]
    assert b"RIFF" in await request.body()
    return {"text": "What is 2+2?"}


@app.post("/v1/audio/speech")
async def speak(request: Request):
    from fastapi.responses import Response

    body = await request.json()
    assert body["response_format"] == "pcm"
    assert body["input"] == "smoke-voice2+2 = 4"
    return Response(b"\x01\x02" * 240, media_type="audio/pcm")
