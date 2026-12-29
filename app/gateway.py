"""Entry point for internal text calls. Callers supply authenticated user IDs."""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import aclosing

import httpx

from app import provider
from app.catalog import load_catalog
from app.ledger import Ledger
from app.voice import Audio


class Gateway:
    def __init__(self, client: httpx.AsyncClient, ledger: Ledger):
        self._client = client
        self._ledger = ledger
        self._models = load_catalog()
        self.audio = Audio(client, ledger, self._models)

    @classmethod
    def from_env(cls, client: httpx.AsyncClient) -> "Gateway":
        return cls(
            client,
            Ledger(os.environ["LEDGER_PATH"], int(os.environ["DAILY_LIMIT_NANOS"])),
        )

    async def stream(
        self, *, user_id: str, request_id: str, route: str, prompt: str
    ) -> AsyncGenerator[str, None]:
        model = self._models[route]
        provider.validate_prompt(model, prompt)
        if not os.environ.get(model.api_key_env, "").strip():
            raise provider.ProviderError("missing provider credential")
        maximum = (
            model.max_input_tokens * model.input_nanos
            + model.max_output_tokens * model.output_nanos
        )
        await asyncio.to_thread(
            self._ledger.reserve, user_id, request_id, model.name, maximum
        )
        # Without definitive usage the original hold survives cancellation or failure.
        async with aclosing(provider.stream(self._client, model, prompt)) as events:
            async for event in events:
                if isinstance(event, str):
                    yield event
                else:
                    cost = (
                        event.input_tokens * model.input_nanos
                        + event.output_tokens * model.output_nanos
                    )
                    await asyncio.to_thread(
                        self._ledger.settle,
                        request_id,
                        event.input_tokens,
                        event.output_tokens,
                        cost,
                    )
