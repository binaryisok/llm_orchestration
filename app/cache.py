import hashlib
import json

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app import prompts


class Cache:
    def __init__(self, url: str):
        self.redis = Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)

    @staticmethod
    def key(kind: str, *parts: str) -> str:
        return (
            "jee:v1:"
            + kind
            + ":"
            + hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        )

    async def get(self, key: str) -> str | None:
        try:
            value = await self.redis.get(key)
            return value.decode() if isinstance(value, bytes) else None
        except RedisError:
            return None

    async def put(self, key: str, value: str) -> None:
        try:
            await self.redis.set(key, value, ex=300)
        except RedisError:
            pass

    async def topic(self, user: str, question: str) -> str:
        key = self.key("topic", user, prompts.TUTOR.version, question)
        if hit := await self.get(key):
            return hit
        prompt = prompts.tutor(question)
        await self.put(key, prompt)
        return prompt
