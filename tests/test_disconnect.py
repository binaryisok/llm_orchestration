import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException, Request
from starlette.types import Message

from app.chat import Chat, chat
from app.gateway import Gateway
from app.ledger import Ledger
from app.main import create_app


@pytest.mark.parametrize("disconnect", [True, False])
def test_abandon_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disconnect: bool
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", uuid4().hex)
    monkeypatch.setenv("USER_CONCURRENCY", "1")
    started = asyncio.Event()
    closed = asyncio.Event()
    gone = asyncio.Event()

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            started.set()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            closed.set()

    async def receive() -> Message:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def run() -> None:
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, stream=Stalled())
        )
        async with asyncio.timeout(3), httpx.AsyncClient(transport=transport) as client:
            app = create_app(True)
            ledger = Ledger(tmp_path / "usage", 10**9)
            gateway = Gateway(client, ledger)
            app.state.gateway = gateway
            request = Request({"type": "http", "app": app}, receive)
            request.state.owner = uuid4()
            task = asyncio.create_task(chat(request, Chat(text="help")))
            await started.wait()
            if disconnect:
                gone.set()
                with pytest.raises(HTTPException) as exc:
                    await task
                assert exc.value.status_code == 499
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert closed.is_set()
            with gateway.slot(str(request.state.owner)):
                assert ledger.spent(str(request.state.owner)) > 0

    asyncio.run(run())
