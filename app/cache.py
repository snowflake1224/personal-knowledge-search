"""Short-lived search cache in Redis. Every call degrades to a cache miss if Redis is unavailable."""
from __future__ import annotations

import redis
import redis.asyncio as aioredis

from .core import settings

_client = aioredis.from_url(
    settings.redis_url, decode_responses=True, socket_connect_timeout=0.5, socket_timeout=0.5
)


async def get(key: str) -> str | None:
    try:
        return await _client.get(key)
    except redis.RedisError:
        return None


async def put(key: str, value: str, ttl_seconds: int) -> None:
    try:
        await _client.setex(key, ttl_seconds, value)
    except redis.RedisError:
        pass


async def invalidate_owner(owner_id: str) -> None:
    try:
        async for key in _client.scan_iter(match=f"search:{owner_id}:*", count=250):
            await _client.delete(key)
    except redis.RedisError:
        pass  # entries expire after 60 seconds anyway


def invalidate_owner_sync(owner_id: str) -> None:
    """Worker-side variant (Celery tasks are synchronous)."""
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=0.5)
    try:
        for key in client.scan_iter(match=f"search:{owner_id}:*", count=250):
            client.delete(key)
    except redis.RedisError:
        pass
    finally:
        client.close()
