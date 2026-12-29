import asyncio
from contextlib import aclosing
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app.ledger import BudgetExceeded
from app.pipeline import Frame, Text, generate
from app.provider import ProviderError
from app.service import identity

router = APIRouter()


class Chat(Frame):
    text: str = Field(max_length=6000, pattern=r"\S")


@router.post("/internal/v1/chat")
async def chat(request: Request, body: Chat) -> dict[str, str]:
    state = request.app.state
    owner = await identity(state.client, request.headers.get("authorization", ""))
    key = uuid4().hex
    turn = Text(type="text", client_message_id=key, text=body.text)
    try:
        async with (
            asyncio.timeout(180),
            aclosing(generate(state.gateway, str(owner), key, turn)) as stream,
        ):
            return {"text": "".join([part async for _, part in stream])}
    except BudgetExceeded as exc:
        raise HTTPException(429) from exc
    except ValueError as exc:
        raise HTTPException(400) from exc
    except (ProviderError, TimeoutError) as exc:
        raise HTTPException(503) from exc
