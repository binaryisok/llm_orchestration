import asyncio
import secrets
from pathlib import Path

import httpx
import pytest

from app.catalog import load_catalog
from app.gateway import Gateway
from app.ledger import BudgetExceeded, DuplicateRequest, Ledger
from app.provider import ProviderError

MODEL = load_catalog()["tutor"]
MAXIMUM = (
    MODEL.max_input_tokens * MODEL.input_nanos
    + MODEL.max_output_tokens * MODEL.output_nanos
)
TEXT = 'data: {"choices":[{"delta":{"content":"4"}}]}\n\n'
END = 'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":1}}\n\ndata: [DONE]\n\n'


@pytest.mark.parametrize(
    "mode", ["success", "disconnect", "truncated", "denied", "missing", "invalid"]
)
def test_accounting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    path = tmp_path / "ledger.sqlite"
    limit = MAXIMUM - int(mode == "denied")
    monkeypatch.setenv("LEDGER_PATH", str(path))
    monkeypatch.setenv("DAILY_LIMIT_NANOS", str(limit))
    monkeypatch.setenv(
        MODEL.api_key_env, "" if mode == "missing" else secrets.token_hex()
    )
    ledger = Ledger(path, limit)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert ledger.spent("student") == MAXIMUM
        return httpx.Response(200, text=TEXT if mode == "truncated" else TEXT + END)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            gateway = Gateway.from_env(client)
            args = {
                "user_id": "student",
                "request_id": "r1",
                "route": "tutor",
                "prompt": "" if mode == "invalid" else "2+2",
            }
            events = gateway.stream(**args)
            if mode in {"denied", "missing", "invalid"}:
                with pytest.raises(
                    {
                        "denied": BudgetExceeded,
                        "missing": ProviderError,
                        "invalid": ValueError,
                    }[mode]
                ):
                    await anext(events)
                assert ledger.spent("student") == calls == 0
                return
            assert await anext(events) == "4"
            if mode == "disconnect":
                await events.aclose()
            elif mode == "truncated":
                with pytest.raises(ProviderError):
                    await anext(events)
            else:
                with pytest.raises(StopAsyncIteration):
                    await anext(events)
            with pytest.raises(DuplicateRequest):
                await anext(gateway.stream(**args))
            assert calls == 1
            assert ledger.spent("student") == (
                10 * MODEL.input_nanos + MODEL.output_nanos
                if mode == "success"
                else MAXIMUM
            )

    asyncio.run(run())
