import asyncio
import base64
import io
import wave
from collections.abc import AsyncGenerator

import httpx

from app.catalog import Model
from app.ledger import Ledger
from app.transport import ProviderError, call, credentials


class Audio:
    def __init__(
        self, client: httpx.AsyncClient, ledger: Ledger, models: dict[str, Model]
    ):
        self.client = client
        self.ledger = ledger
        self.models = models

    async def reserve(
        self, model: Model, user: str, key: str, units: int
    ) -> dict[str, str]:
        if not 0 < units <= model.max_input_tokens:
            raise ValueError
        headers = credentials(model)
        await asyncio.to_thread(
            self.ledger.reserve, user, key, model.name, units * model.input_nanos
        )
        return headers

    async def transcribe(self, user: str, key: str, encoded: str) -> str:
        model = self.models["transcribe"]
        pcm = base64.b64decode(encoded, validate=True)
        if len(pcm) % 2:
            raise ValueError
        seconds = (len(pcm) + 31999) // 32000
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(pcm)
        headers = await self.reserve(model, user, key, seconds)
        async with call(
            self.client,
            model,
            headers=headers,
            data={"model": model.name},
            files={"file": ("audio.wav", buf.getvalue(), "audio/wav")},
        ) as response:
            await response.aread()
            text = response.json()["text"]
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > model.max_output_tokens
        ):
            raise ProviderError("invalid audio provider output")
        await asyncio.to_thread(
            self.ledger.settle, key, seconds, 0, seconds * model.input_nanos
        )
        return text

    async def speak(self, user: str, key: str, text: str) -> AsyncGenerator[str]:
        model = self.models["speak"]
        headers = await self.reserve(model, user, key, len(text))
        total = 0
        async with call(
            self.client,
            model,
            headers=headers,
            json={
                "model": model.name,
                "voice": model.voice,
                "input": text,
                "response_format": "pcm",
            },
        ) as response:
            async for chunk in response.aiter_bytes(16384):
                total += len(chunk)
                if total > model.max_output_tokens or len(chunk) % 2:
                    raise ValueError
                yield base64.b64encode(chunk).decode()
        if not total:
            raise ProviderError("invalid audio provider output")
        await asyncio.to_thread(
            self.ledger.settle, key, len(text), 0, len(text) * model.input_nanos
        )
