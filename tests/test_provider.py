import asyncio
import json
import secrets

import httpx
import pytest

from app.catalog import load_catalog
from app.provider import ProviderError, Usage, stream

TEXT = 'data: {"choices":[{"delta":{"content":"π"}}]}\n\n'
USAGE = (
    'data: {"choices":[],\ndata: "usage":{"prompt_tokens":8,"completion_tokens":1}}\n\n'
)
DONE = "data: [DONE]\n\n"
MODEL = load_catalog()["tutor"]


@pytest.fixture(autouse=True)
def credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL.api_key_env, secrets.token_hex())


async def collect(
    calls: list[httpx.Request], statuses: list[int], payload: str, prompt: str = "pi"
) -> list[str | Usage]:
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status = statuses.pop(0)
        if status == 0:
            raise httpx.ConnectTimeout("connect")
        return httpx.Response(status, text=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        return [event async for event in stream(client, MODEL, prompt)]


def test_request_and_retries() -> None:
    calls: list[httpx.Request] = []
    payload = (
        ': heartbeat\n\ndata: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
        + TEXT
        + USAGE
        + DONE
    )
    assert asyncio.run(collect(calls, [0, 429, 200], payload)) == ["π", Usage(8, 1)]
    assert len(calls) == 3
    for call in calls:
        assert str(call.url) == MODEL.endpoint
        assert call.method == "POST"
        assert "authorization" in call.headers
        assert json.loads(call.content) == {
            "model": MODEL.name,
            "messages": [{"role": "user", "content": "pi"}],
            "max_completion_tokens": MODEL.max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }


@pytest.mark.parametrize(
    "payload",
    [
        TEXT,
        TEXT + DONE,
        TEXT + USAGE,
        TEXT + USAGE + TEXT + DONE,
        TEXT + "data: malformed\n\n",
        USAGE.replace(":8", ":-1") + DONE,
    ],
)
def test_invalid_stream_never_replayed(payload: str) -> None:
    calls: list[httpx.Request] = []
    with pytest.raises(ProviderError):
        asyncio.run(collect(calls, [200], payload))
    assert len(calls) == 1


@pytest.mark.parametrize("status,count", [(401, 1), (302, 1), (503, 3)])
def test_errors(status: int, count: int) -> None:
    calls: list[httpx.Request] = []
    with pytest.raises(ProviderError) as error:
        asyncio.run(collect(calls, [status] * count, "sensitive"))
    assert len(calls) == count
    assert "sensitive" not in str(error.value)


def test_no_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []
    monkeypatch.delenv(MODEL.api_key_env)
    with pytest.raises(ProviderError):
        asyncio.run(collect(calls, [], ""))
    with pytest.raises(ValueError):
        asyncio.run(collect(calls, [], "", "π" * MODEL.max_input_tokens))
    assert not calls
