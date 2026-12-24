"""
Live indexing progress over Redis pub/sub, streamed to the browser as Server-Sent Events.

Events are hints for the UI, not the record: the `documents` table stays the source of truth. A client
that misses events (Redis restart, dropped connection) refetches when its stream reconnects, so a lost
event delays an update instead of corrupting state.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import redis
import redis.asyncio as aioredis

from .core import settings


def channel(owner_id: str) -> str:
    return f"events:{owner_id}"


async def publish(client: aioredis.Redis, owner_id: str, event: dict[str, Any]) -> None:
    try:
        await client.publish(channel(owner_id), json.dumps({"type": "document", **event}))
    except redis.RedisError:
        pass


class Publisher:
    """Used by a Celery task. Its client belongs to the task's event loop, like the task's engine."""

    def __init__(self) -> None:
        self._client: aioredis.Redis | None = None

    async def stage(self, owner_id: str, document_id: str, version: int, stage: str, **extra: Any) -> None:
        if self._client is None:
            self._client = aioredis.from_url(
                settings.redis_url, socket_connect_timeout=0.5, socket_timeout=0.5
            )
        await publish(self._client, owner_id,
                      {"document_id": document_id, "version": version, "stage": stage, **extra})

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()


class Subscription:
    """One SSE client's subscription. Holds a dedicated Redis connection until the stream ends."""

    def __init__(self, client: aioredis.Redis, pubsub: aioredis.client.PubSub) -> None:
        self._client, self._pubsub = client, pubsub

    async def frames(
        self, is_disconnected: Callable[[], Awaitable[bool]], heartbeat_seconds: float = 15.0
    ) -> AsyncIterator[str]:
        try:
            # `ready` tells the client to reconcile with a fresh fetch: anything published before
            # this point was missed.
            yield "retry: 3000\nevent: ready\ndata: {}\n\n"
            while not await is_disconnected():
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=heartbeat_seconds
                )
                if message is None:
                    # Comment frame: keeps proxies from closing an idle connection.
                    yield ": keepalive\n\n"
                    continue
                yield f"event: document\ndata: {message['data']}\n\n"
        finally:
            await self.close()

    async def close(self) -> None:
        try:
            await self._pubsub.aclose()
        finally:
            await self._client.aclose()


async def subscribe(owner_id: str) -> Subscription:
    """Raises `redis.RedisError` if Redis is unreachable, so the API can answer 503 up front."""
    client = aioredis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=0.5)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(channel(owner_id))
    except BaseException:
        await pubsub.aclose()
        await client.aclose()
        raise
    return Subscription(client, pubsub)
