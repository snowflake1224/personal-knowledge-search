"""Fixed-window rate limits in Redis. Like the cache, a Redis outage lets requests through."""
from __future__ import annotations

import time

import redis
from fastapi import HTTPException

from . import cache

clock = time.time


async def hit(scope: str, subject: str, limit: int, window_seconds: int = 60) -> None:
    """Counts one request for `subject` in the current window; raises 429 once `limit` is passed."""
    now = clock()
    window = int(now // window_seconds)
    key = f"rate:{scope}:{subject}:{window}"
    try:
        pipe = cache._client.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, window_seconds + 1)
        count, _ = await pipe.execute()
    except redis.RedisError:
        return
    if count > limit:
        retry_after = max(1, int(window_seconds - now % window_seconds))
        raise HTTPException(429, "Too many requests", headers={"Retry-After": str(retry_after)})
