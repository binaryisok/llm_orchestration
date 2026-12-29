"""Shared transport policy for paid calls."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from random import uniform
from typing import Any

import httpx

from app.catalog import Model
from app.metrics import streams

TIMEOUT = httpx.Timeout(connect=5, pool=5, write=15, read=30)
ATTEMPTS = 3
TRANSIENT = {408, 429, 500, 502, 503, 504}
ERROR_CODES = {
    502: "upstream_unavailable",
    503: "service_unavailable",
    504: "upstream_timeout",
}


class ProviderError(Exception):
    """Only sanitized messages may cross the provider boundary."""

    def __init__(self, message: str, status: int = 502):
        self.status = status
        self.code = ERROR_CODES[status]
        super().__init__(message)


def credentials(model: Model) -> dict[str, str]:
    key = os.getenv(model.api_key_env, "").strip()
    if not key:
        raise ProviderError("missing provider credential", 503)
    return {"Authorization": f"Bearer {key}"}


@asynccontextmanager
async def call(
    client: httpx.AsyncClient, model: Model, **kwargs: Any
) -> AsyncIterator[httpx.Response]:
    with streams.track_inprogress():
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(uniform(0, 0.1 * 2 ** (attempt - 1)))
            accepted = False
            try:
                async with client.stream(
                    "POST",
                    model.endpoint,
                    timeout=TIMEOUT,
                    follow_redirects=False,
                    **kwargs,
                ) as response:
                    status = response.status_code
                    if status == 200:
                        # Never replay an accepted call, even before the first delta.
                        accepted = True
                        yield response
                        return
                    if status in TRANSIENT and attempt + 1 < ATTEMPTS:
                        continue
                    mapped = {408: 504, 504: 504, 429: 503, 503: 503}.get(status, 502)
                    raise ProviderError("provider rejected request", mapped)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                if accepted or attempt + 1 == ATTEMPTS:
                    raise ProviderError(
                        "provider connection failed",
                        504 if isinstance(exc, httpx.TimeoutException) else 502,
                    ) from None
            except httpx.TimeoutException:
                raise ProviderError("provider timed out", 504) from None
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                raise ProviderError(
                    "invalid or interrupted provider response"
                ) from None
