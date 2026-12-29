import asyncio
from collections.abc import Coroutine
from contextlib import aclosing
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app import prompts
from app.pipeline import Frame, Text, generate
from app.provider import ProviderError

router = APIRouter()


class Chat(Frame):
    text: str = Field(max_length=6000, pattern=r"\S")


async def _disconnect(request: Request) -> None:
    # The caller has consumed the request body.
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post("/internal/v1/chat")
async def chat(request: Request, body: Chat) -> dict[str, str]:
    request.state.prompt_version = prompts.TUTOR.version
    gateway = request.app.state.gateway.for_tier(
        getattr(request.state, "tier", None), "tutor"
    )
    owner = request.state.owner
    key = uuid4().hex
    turn = Text(type="text", client_message_id=key, text=body.text)

    async def collect() -> str:
        async with aclosing(generate(gateway, str(owner), key, turn)) as stream:
            return "".join([part async for _, part in stream])

    return {"text": await run_turn(request, collect())}


async def run_turn[T](request: Request, result: Coroutine[Any, Any, T]) -> T:
    try:
        async with asyncio.timeout(180):
            generation = asyncio.create_task(result)
            disconnected = asyncio.create_task(_disconnect(request))
            tasks = (generation, disconnected)
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if generation.done():
                    return generation.result()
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
