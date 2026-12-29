import asyncio
from contextlib import aclosing
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app.pipeline import Frame, Text, generate
from app.provider import ProviderError

router = APIRouter()


class Chat(Frame):
    text: str = Field(max_length=6000, pattern=r"\S")


async def _disconnect(request: Request) -> None:
    # FastAPI has already consumed and validated the complete chat body.
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post("/internal/v1/chat")
async def chat(request: Request, body: Chat) -> dict[str, str]:
    state = request.app.state
    owner = request.state.owner
    key = uuid4().hex
    turn = Text(type="text", client_message_id=key, text=body.text)

    async def collect() -> str:
        async with aclosing(generate(state.gateway, str(owner), key, turn)) as stream:
            return "".join([part async for _, part in stream])

    try:
        async with asyncio.timeout(180):
            generation = asyncio.create_task(collect())
            disconnected = asyncio.create_task(_disconnect(request))
            tasks = (generation, disconnected)
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if generation.done():
                    return {"text": generation.result()}
                disconnected.result()
                raise HTTPException(499)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except ValueError as exc:
        raise HTTPException(400) from exc
    except ProviderError as exc:
        raise HTTPException(exc.status) from exc
    except TimeoutError as exc:
        raise HTTPException(504) from exc
