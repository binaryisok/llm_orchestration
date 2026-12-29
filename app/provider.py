"""Internal OpenAI-compatible text adapter. Call through the budget gateway."""

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.catalog import Model


class ProviderError(Exception):
    """Safe to surface internally without provider payloads or credentials."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int


class _Counts(BaseModel):
    model_config = ConfigDict(strict=True)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)


class _Delta(BaseModel):
    content: str | None = None


class _Choice(BaseModel):
    delta: _Delta


class _Chunk(BaseModel):
    choices: list[_Choice] = Field(max_length=1)
    usage: _Counts | None = None


def validate_prompt(model: Model, prompt: str) -> None:
    # Upper bound for byte-level BPE plus framing for a single user message.
    if not prompt.strip() or len(prompt.encode()) + 32 > model.max_input_tokens:
        raise ValueError("empty or oversized prompt")


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    lines: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif not line and lines:
            yield "\n".join(lines)
            lines.clear()


async def _decode(response: httpx.Response, model: Model) -> AsyncIterator[str | Usage]:
    usage = None
    async for data in _events(response):
        if data == "[DONE]" and usage is not None:
            yield usage
            return
        if usage is not None:
            raise ProviderError("unexpected event after usage")
        chunk = _Chunk.model_validate_json(data)
        if chunk.choices and (text := chunk.choices[0].delta.content):
            yield text
        if counts := chunk.usage:
            if (
                counts.prompt_tokens > model.max_input_tokens
                or counts.completion_tokens > model.max_output_tokens
            ):
                raise ProviderError("usage outside configured limits")
            usage = Usage(counts.prompt_tokens, counts.completion_tokens)
    raise ProviderError("incomplete stream")


async def stream(
    client: httpx.AsyncClient, model: Model, prompt: str
) -> AsyncGenerator[str | Usage, None]:
    validate_prompt(model, prompt)
    key = os.environ.get(model.api_key_env, "").strip()
    if not key:
        raise ProviderError("missing provider credential")
    body = {
        "model": model.name,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": model.max_output_tokens,
    }
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(0.1 * 2 ** (attempt - 1))
        connected = False
        try:
            async with client.stream(
                "POST",
                model.endpoint,
                json=body,
                follow_redirects=False,
                headers={"Authorization": f"Bearer {key}"},
                timeout=30,
            ) as response:
                connected = True
                if response.status_code in {408, 429, 500, 502, 503, 504}:
                    continue
                if response.status_code != 200:
                    raise ProviderError(
                        f"provider returned HTTP {response.status_code}"
                    )
                async for event in _decode(response, model):
                    yield event
                return
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if connected:
                raise ProviderError("provider stream interrupted") from None
        except (httpx.HTTPError, ValueError):
            raise ProviderError("invalid or interrupted provider stream") from None
    raise ProviderError("provider retries exhausted")
