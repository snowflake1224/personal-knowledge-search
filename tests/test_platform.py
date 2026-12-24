"""Pagination, sessions, rate limits, request ids and live indexing events, against real Postgres and Redis."""
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import redis
import redis.asyncio as aioredis
from jose import jwt
from test_api import add_note, find

from app import cache, events, ratelimit
from app.core import settings
from app.main import REFRESH_COOKIE


@pytest.fixture
async def redis_up():
    client = aioredis.from_url(settings.redis_url, socket_connect_timeout=0.5)
    try:
        await client.ping()
    except (redis.RedisError, OSError):
        pytest.skip("Redis is not reachable")
    finally:
        await client.aclose()


@pytest.fixture
def frozen_clock(monkeypatch):
    """Pins the rate-limit window so a test cannot straddle a minute boundary."""
    monkeypatch.setattr(ratelimit, "clock", lambda: 1_800_000_010.0)


def owner_of(headers: dict[str, str]) -> str:
    return jwt.get_unverified_claims(headers["Authorization"].removeprefix("Bearer "))["sub"]


async def test_documents_are_keyset_paginated_newest_first(client, queue, register):
    headers = await register()
    created = [(await add_note(client, headers, f"Page note {i}", f"pagination body {i}"))["id"]
               for i in range(7)]
    first = (await client.get("/documents", headers=headers, params={"limit": 3})).json()
    assert [d["id"] for d in first["items"]] == created[::-1][:3] and first["next_cursor"]
    # A document added mid-scroll goes to the top; it neither repeats nor hides older ones.
    await add_note(client, headers, "Arrived later", "late pagination body")
    seen, cursor = [d["id"] for d in first["items"]], first["next_cursor"]
    while cursor:
        page = (await client.get("/documents", headers=headers,
                                 params={"limit": 3, "cursor": cursor})).json()
        seen += [d["id"] for d in page["items"]]
        cursor = page["next_cursor"]
    assert seen == created[::-1]
    bad = await client.get("/documents", headers=headers, params={"cursor": "not-a-cursor"})
    assert bad.status_code == 422


async def test_library_filters_and_stats(client, queue, register):
    headers = await register()
    await add_note(client, headers, "Budget 100% final", "percent sign title")
    await add_note(client, headers, "Budget draft", "draft title", "markdown")
    await queue.drain()
    await add_note(client, headers, "Still queued", "not drained yet")
    literal = (await client.get("/documents", headers=headers, params={"q": "100%"})).json()
    assert [d["title"] for d in literal["items"]] == ["Budget 100% final"]
    wildcard = (await client.get("/documents", headers=headers, params={"q": "%"})).json()
    assert [d["title"] for d in wildcard["items"]] == ["Budget 100% final"]
    queued = (await client.get("/documents", headers=headers, params={"status": "queued"})).json()
    assert [d["title"] for d in queued["items"]] == ["Still queued"]
    stats = (await client.get("/documents/stats", headers=headers)).json()
    assert stats == {"total": 3, "by_status": {"ready": 2, "queued": 1},
                     "by_source": {"note": 2, "markdown": 1}}


async def test_refresh_tokens_rotate_and_a_reused_token_ends_the_session(client):
    email = f"session-{uuid.uuid4().hex[:8]}@example.test"
    registered = await client.post("/auth/register", json={"email": email, "password": "long-password-1"})
    cookie = registered.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Path=/auth" in cookie and "SameSite=strict" in cookie
    first = registered.cookies[REFRESH_COOKIE]
    client.cookies.clear()

    async def refresh(raw: str | None):
        headers = {"Cookie": f"{REFRESH_COOKIE}={raw}"} if raw else {}
        response = await client.post("/auth/refresh", headers=headers)
        client.cookies.clear()
        return response

    rotated = await refresh(first)
    assert rotated.status_code == 200
    second = rotated.cookies[REFRESH_COOKIE]
    assert second != first
    access = {"Authorization": f"Bearer {rotated.json()['access_token']}"}
    assert (await client.get("/documents", headers=access)).status_code == 200
    # Replaying the rotated token revokes the whole family, including the newest token.
    assert (await refresh(first)).status_code == 401
    assert (await refresh(second)).status_code == 401
    assert (await refresh(None)).status_code == 401

    login = await client.post("/auth/token", data={"username": email, "password": "long-password-1"})
    third = login.cookies[REFRESH_COOKIE]
    client.cookies.clear()
    logout = await client.post("/auth/logout", headers={"Cookie": f"{REFRESH_COOKIE}={third}"})
    assert logout.status_code == 204
    assert (await refresh(third)).status_code == 401


async def test_only_unexpired_access_tokens_are_accepted(client, register):
    sub = owner_of(await register())

    def token(**claims):
        payload = {"sub": sub, "type": "access", "exp": datetime.now(UTC) + timedelta(minutes=5), **claims}
        return {"Authorization": "Bearer " + jwt.encode(payload, settings.jwt_secret, algorithm="HS256")}

    assert (await client.get("/documents", headers=token())).status_code == 200
    expired = token(exp=datetime.now(UTC) - timedelta(seconds=1))
    assert (await client.get("/documents", headers=expired)).status_code == 401
    assert (await client.get("/documents", headers=token(type="refresh"))).status_code == 401


async def test_login_is_rate_limited_per_address_and_account(client, redis_up, frozen_clock,
                                                             monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_login_per_minute", 2)
    email = f"limited-{uuid.uuid4().hex[:8]}@example.test"
    statuses = []
    for _ in range(3):
        response = await client.post("/auth/token", data={"username": email, "password": "wrong-pass-1"})
        statuses.append(response.status_code)
    assert statuses == [401, 401, 429]
    assert response.headers["retry-after"] == "50"
    other = await client.post("/auth/token", data={"username": "x" + email, "password": "wrong-pass-1"})
    assert other.status_code == 401


async def test_search_rate_limit_fails_open_without_redis(client, queue, register, redis_up,
                                                         frozen_clock, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_search_per_minute", 2)
    headers = await register()
    await find(client, headers, "anything")
    await find(client, headers, "anything")
    limited = await client.get("/search", headers=headers, params={"q": "anything"})
    assert limited.status_code == 429 and limited.json()["detail"] == "Too many requests"
    assert (await find(client, await register(), "anything"))["hits"] == []
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, socket_timeout=0.2)
    monkeypatch.setattr(cache, "_client", dead)
    assert (await client.get("/search", headers=headers, params={"q": "anything"})).status_code == 200


async def test_every_response_carries_a_request_id(client):
    generated = (await client.get("/health")).headers["x-request-id"]
    assert len(generated) == 32 and int(generated, 16) >= 0
    echoed = await client.get("/health", headers={"X-Request-ID": "trace-123.abc"})
    assert echoed.headers["x-request-id"] == "trace-123.abc"
    for unsafe in ("has spaces <and> markup", "x" * 65):
        replaced = await client.get("/health", headers={"X-Request-ID": unsafe})
        assert replaced.headers["x-request-id"] != unsafe
        assert len(replaced.headers["x-request-id"]) == 32


async def read_stages(frames, want: int) -> list[dict]:
    """Collects `want` document events, skipping keepalives; gives up after 30 idle heartbeats."""
    stages, idle = [], 0
    while len(stages) < want and idle < 30:
        frame = await anext(frames)
        if frame.startswith("event: document"):
            stages.append(json.loads(frame.split("data: ", 1)[1]))
        else:
            idle += 1
    return stages


async def test_indexing_progress_is_streamed_to_the_owner_only(client, queue, register, redis_up):
    alice, bob = await register(), await register()

    async def never_disconnected() -> bool:
        return False

    alice_stream = (await events.subscribe(owner_of(alice))).frames(never_disconnected, 0.1)
    bob_stream = (await events.subscribe(owner_of(bob))).frames(never_disconnected, 0.1)
    try:
        assert "event: ready" in await anext(alice_stream)
        assert "event: ready" in await anext(bob_stream)
        doc = await add_note(client, alice, "Streamed", "progress events for the owner")
        assert await queue.drain() == ["indexed"]
        got = await read_stages(alice_stream, 4)
        assert [(e["stage"], e["document_id"], e["version"]) for e in got] == [
            (stage, doc["id"], 1) for stage in ("queued", "parsing", "embedding", "ready")]
        assert got[-1]["chunks"] == 1

        broken = await client.post("/documents/upload", headers=alice,
                                   files={"file": ("broken.pdf", b"not really a pdf")},
                                   data={"source_type": "pdf"})
        with pytest.raises(ValueError):
            await queue.drain()
        failed = await read_stages(alice_stream, 3)
        assert [e["stage"] for e in failed] == ["queued", "parsing", "failed"]
        assert failed[-1]["document_id"] == broken.json()["id"] and "signature" in failed[-1]["error"]

        await client.delete(f"/documents/{doc['id']}", headers=alice)
        assert [e["stage"] for e in await read_stages(alice_stream, 1)] == ["deleted"]
        assert await read_stages(bob_stream, 1) == []
    finally:
        await alice_stream.aclose()
        await bob_stream.aclose()


async def test_event_stream_needs_a_token_and_reports_a_redis_outage(client, register, monkeypatch):
    assert (await client.get("/events")).status_code == 401
    headers = await register()
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    response = await client.get("/events", headers=headers)
    assert response.status_code == 503
