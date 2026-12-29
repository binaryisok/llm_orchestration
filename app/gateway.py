"""Entry point for internal text calls. Callers supply authenticated user IDs."""

import asyncio
import os
from collections.abc import AsyncGenerator, Iterator
from contextlib import AbstractContextManager, aclosing, contextmanager
from copy import copy

import httpx

from app import provider
from app.cache import Cache
from app.catalog import load_config
from app.ledger import Ledger, MinuteUsage
from app.metrics import provider_errors
from app.transport import credentials
from app.voice import Audio


class Gateway:
    def __init__(self, client: httpx.AsyncClient, ledger: Ledger):
        self.cache: Cache | None = None
        self.limit = int(os.getenv("USER_CONCURRENCY", "2"))
        self.stream_limit = int(os.getenv("USER_STREAM_LIMIT", "2"))
        if self.stream_limit < 1:
            raise ValueError("USER_STREAM_LIMIT")
        if self.limit < 1:
            raise ValueError("USER_CONCURRENCY")
        self._client = client
        self._ledger = ledger
        self._models, self.routing = load_config()
        self.audio = Audio(client, ledger, self._models)

    def for_tier(self, tier: str | None, *routes: str) -> "Gateway":
        scoped = copy(self)
        scoped._models = {
            route: self.routing.select(self._models, tier, route) for route in routes
        }
        scoped.audio = Audio(self._client, self._ledger, scoped._models)
        return scoped

    def usage(self, user: str) -> MinuteUsage:
        return self._ledger.usage(user)

    def stream_slot(self, user: str) -> AbstractContextManager[None]:
        # Separate lock namespace so a socket can still acquire a model turn.
        return self._ledger.slot("socket:" + user, self.stream_limit)

    @contextmanager
    def slot(self, user: str) -> Iterator[None]:
        with self._ledger.slot(user, self.limit):
            try:
                yield
            except provider.ProviderError as exc:
                provider_errors.labels(exc.code).inc()
                raise

    @classmethod
    def from_env(cls, client: httpx.AsyncClient) -> "Gateway":
        return cls(
            client,
            Ledger(
                os.environ["LEDGER_PATH"],
                int(os.environ["DAILY_LIMIT_NANOS"]),
                requests_per_minute=int(os.getenv("USER_REQUESTS_PER_MINUTE", "60")),
                tokens_per_minute=int(os.getenv("USER_TOKENS_PER_MINUTE", "100000")),
            ),
        )

    async def stream(
        self, *, user_id: str, request_id: str, route: str, prompt: str
    ) -> AsyncGenerator[str, None]:
        with self.slot(user_id):
            async with aclosing(
                self.admitted_stream(
                    user_id=user_id, request_id=request_id, route=route, prompt=prompt
                )
            ) as stream:
                async for chunk in stream:
                    yield chunk

    async def admitted_stream(
        self, *, user_id: str, request_id: str, route: str, prompt: str
    ) -> AsyncGenerator[str, None]:
        """Caller holds a slot across the entire turn, including nested audio."""
        model = self._models[route]
        provider.validate_prompt(model, prompt)
        credentials(model)
        maximum = (
            model.max_input_tokens * model.input_nanos
            + model.max_output_tokens * model.output_nanos
        )
        await asyncio.to_thread(
            self._ledger.reserve,
            user_id,
            request_id,
            model.name,
            maximum,
            model.max_input_tokens + model.max_output_tokens,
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
