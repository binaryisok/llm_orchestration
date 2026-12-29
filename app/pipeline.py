from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app import prompts
from app.gateway import Gateway
from app.tracing import current, tracer

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]


class Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Auth(Frame):
    type: Literal["auth"]
    version: Literal[2]
    conversation_id: Key
    last_event_id: int = Field(default=0, ge=0, lt=2**63)


class Text(Frame):
    type: Literal["text"]
    client_message_id: Key
    text: str = Field(max_length=6000, pattern=r"\S")


class Voice(Frame):
    type: Literal["voice"]
    client_message_id: Key
    audio: str = Field(min_length=4, max_length=2560000)


class Interrupt(Frame):
    type: Literal["interrupt"]
    client_message_id: Key


class Heartbeat(Frame):
    type: Literal["ping", "pong"]


incoming = TypeAdapter(
    Annotated[Text | Voice | Interrupt | Heartbeat, Field(discriminator="type")]
)


Content = Literal["transcript", "delta", "audio"]
Terminal = Literal["done", "interrupted", "error"]


class Event(Frame):
    retention: dict[str, str] | None = None
    event_id: int = Field(gt=0)
    client_message_id: Key
    type: Content | Terminal
    data: str


async def generate(
    gateway: Gateway, user: str, key: str, turn: Text | Voice
) -> AsyncGenerator[tuple[Content, str], None]:
    with (
        gateway.slot(user),
        tracer.start_as_current_span(
            "tutor", attributes={"request_id": current.get()}, record_exception=False
        ),
    ):
        if isinstance(turn, Voice):
            question = await gateway.audio.transcribe(user, key + ":stt", turn.audio)
            yield "transcript", question
        else:
            question = turn.text
        template = prompts.VOICE if isinstance(turn, Voice) else prompts.TUTOR
        prompt = (
            await gateway.cache.topic(user, question)
            if gateway.cache and isinstance(turn, Text)
            else template.render(question)
        )
        pending = ""
        index = 0
        async with aclosing(
            gateway.admitted_stream(
                user_id=user, request_id=key, route=template.route, prompt=prompt
            )
        ) as stream:
            async for delta in stream:
                yield "delta", delta
                if isinstance(turn, Voice):
                    pending += delta
                    if len(pending) >= 200 or pending.rstrip().endswith(
                        (".", "?", "!")
                    ):
                        if pending.strip():
                            async with aclosing(
                                gateway.audio.speak(user, f"{key}:tts:{index}", pending)
                            ) as chunks:
                                async for audio in chunks:
                                    yield "audio", audio
                            index += 1
                        pending = ""
        if pending.strip():
            async with aclosing(
                gateway.audio.speak(user, f"{key}:tts:{index}", pending)
            ) as chunks:
                async for audio in chunks:
                    yield "audio", audio
