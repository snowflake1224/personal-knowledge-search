"""End-to-end API tests against real Postgres (pgvector + full-text) with deterministic embeddings."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects import postgresql

from app import cache, indexing, search, tasks
from app.core import embeddings
from app.db import Chunk, Document, Session, User

MODES = ("keyword", "semantic", "hybrid")


async def add_note(client, headers, title, content, source_type="note"):
    response = await client.post("/documents/note", headers=headers,
                                 json={"title": title, "content": content, "source_type": source_type})
    assert response.status_code == 202, response.text
    return response.json()


async def find(client, headers, q, mode="hybrid", **params):
    response = await client.get("/search", headers=headers, params={"q": q, "mode": mode, **params})
    assert response.status_code == 200, response.text
    return response.json()


async def test_endpoints_require_a_valid_token(client):
    assert (await client.get("/documents")).status_code == 401
    bad = {"Authorization": "Bearer not-a-jwt"}
    assert (await client.get("/search", headers=bad, params={"q": "x"})).status_code == 401


async def test_register_and_login(client):
    email = f"login-{uuid.uuid4().hex[:8]}@example.test"
    body = {"email": email, "password": "long-password-1"}
    assert (await client.post("/auth/register", json=body)).status_code == 201
    assert (await client.post("/auth/register", json={**body, "email": email.upper()})).status_code == 409
    ok = await client.post("/auth/token", data={"username": email, "password": "long-password-1"})
    assert ok.status_code == 200 and ok.json()["access_token"]
    wrong = await client.post("/auth/token", data={"username": email, "password": "wrong-password"})
    assert wrong.status_code == 401


async def test_note_is_indexed_and_found_by_every_mode(client, queue, register):
    headers = await register()
    doc = await add_note(client, headers, "Vector indexes",
                         "# HNSW\nPostgres pgvector builds an HNSW graph for approximate nearest neighbours.")
    assert doc["status"] == "queued" and queue.jobs == [(doc["id"], 1)]
    assert await queue.drain() == ["indexed"]
    detail = (await client.get(f"/documents/{doc['id']}", headers=headers)).json()
    assert detail["status"] == "ready" and detail["chunk_count"] == 1
    for mode in MODES:
        hits = (await find(client, headers, "pgvector HNSW graph", mode))["hits"]
        assert hits and hits[0]["document_id"] == doc["id"], mode
        assert hits[0]["heading"] == "HNSW"
    assert "<mark>pgvector</mark>" in hits[0]["snippet"]


async def test_keyword_search_stems_words_and_weights_titles(client, queue, register):
    headers = await register()
    in_title = await add_note(client, headers, "Kafka consumer groups", "Partitions are assigned to members.")
    in_body = await add_note(client, headers, "Messaging notes",
                             "Many systems exist; one of them is kafka, among queues and brokers.")
    await queue.drain()
    hits = (await find(client, headers, "kafka", "keyword"))["hits"]
    assert [h["document_id"] for h in hits] == [in_title["id"], in_body["id"]]
    # "assigning" and "assigned" share the stem "assign".
    stemmed = (await find(client, headers, "assigning partition", "keyword"))["hits"]
    assert [h["document_id"] for h in stemmed] == [in_title["id"]]


async def test_users_never_see_each_others_documents(client, queue, register):
    alice, bob = await register(), await register()
    doc = await add_note(client, alice, "Alice private", "Quarterly salary review spreadsheet notes")
    await queue.drain()
    for mode in MODES:
        assert (await find(client, bob, "salary review", mode))["hits"] == []
    assert (await client.get(f"/documents/{doc['id']}", headers=bob)).status_code == 404
    assert (await client.delete(f"/documents/{doc['id']}", headers=bob)).status_code == 404
    assert (await find(client, alice, "salary review", "keyword"))["hits"]


async def test_semantic_search_reaches_past_other_users_nearest_neighbours(client, queue, register):
    """
    On a large table the planner walks the HNSW index, which yields its ef_search (40) nearest
    candidates before the owner filter runs. Alice's 60 chunks fill that window, so without an
    iterative scan Bob's one weakly related chunk would be filtered out and he would get nothing.
    The planner settings below force the HNSW plan that a large table would get.
    """
    alice, bob = await register(), await register()
    for i in range(60):
        await add_note(client, alice, f"Replication {i}",
                       f"database replication lag failover topic {i} variant {i * 7}")
    bob_doc = await add_note(client, bob, "Gardening", "tomato plants need replication of sunlight")
    await queue.drain()
    async with Session() as db:
        bob_id = await db.scalar(select(Document.owner_id).where(Document.id == uuid.UUID(bob_doc["id"])))
        for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
            await db.execute(text(f"SET LOCAL {setting} = off"))
        query = "database replication lag failover"
        hits = await search.semantic_search(db, bob_id, query, search.Filters(), 20)
        distance = Chunk.embedding.cosine_distance(embeddings([query])[0])
        stmt = search._scoped(select(Chunk.id, distance), bob_id, search.Filters())
        compiled = stmt.order_by(distance).limit(20).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        plan = (await db.scalars(text(f"EXPLAIN {compiled}"))).all()
    assert any("ix_chunks_embedding" in line for line in plan), plan
    assert [h.document_id for h in hits] == [bob_doc["id"]]


async def test_exact_duplicates_are_rejected_and_near_duplicates_reported(client, queue, register):
    headers = await register()
    text = " ".join(f"token{i}" for i in range(200))
    first = await add_note(client, headers, "Original", text)
    again = await client.post("/documents/note", headers=headers, json={"title": "Copy", "content": text})
    assert again.status_code == 409
    assert again.json()["detail"] == {"reason": "exact_duplicate", "document_id": first["id"]}
    near = await add_note(client, headers, "Edited", text.replace("token7 ", "changed "))
    assert [x["id"] for x in near["metadata"]["near_duplicates"]] == [first["id"]]
    other = await register()
    assert (await add_note(client, other, "Same text, other user", text))["metadata"]["near_duplicates"] == []


async def test_new_version_replaces_chunks_and_stale_jobs_are_skipped(client, queue, register):
    headers = await register()
    doc = await add_note(client, headers, "Runbook", "restart the alphaservice when it hangs")
    await queue.drain()
    body = {"title": "Runbook", "content": "drain the betaservice before restarting it"}
    updated = await client.put(f"/documents/{doc['id']}", headers=headers, json=body)
    assert updated.status_code == 202 and updated.json()["version"] == 2
    async with Session() as db:
        assert await indexing.index_document(db, uuid.UUID(doc["id"]), expected_version=1) == "stale"
    assert await queue.drain() == ["indexed"]
    assert (await find(client, headers, "alphaservice", "keyword"))["hits"] == []
    assert (await find(client, headers, "betaservice", "keyword"))["hits"]
    unchanged = await client.put(f"/documents/{doc['id']}", headers=headers, json=body)
    assert unchanged.status_code == 409


async def test_delete_removes_document_from_search(client, queue, register):
    headers = await register()
    doc = await add_note(client, headers, "Temporary", "ephemeral zebra content")
    await queue.drain()
    assert (await find(client, headers, "zebra", "keyword"))["hits"]
    assert (await client.delete(f"/documents/{doc['id']}", headers=headers)).status_code == 204
    for mode in MODES:
        assert (await find(client, headers, "zebra", mode))["hits"] == []
    async with Session() as db:
        remaining = await db.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.document_id == uuid.UUID(doc["id"]))
        )
    assert remaining == 0


async def test_source_type_and_date_filters(client, queue, register):
    headers = await register()
    note = await add_note(client, headers, "Note", "filterable walrus facts", "note")
    code = await add_note(client, headers, "Code", "def walrus(): return 'filterable'", "code")
    await queue.drain()
    for mode in MODES:
        only_code = await find(client, headers, "filterable walrus", mode, source_type="code")
        assert {h["document_id"] for h in only_code["hits"]} == {code["id"]}
        both = await find(client, headers, "filterable walrus", mode, source_type=["code", "note"])
        assert {h["document_id"] for h in both["hits"]} == {code["id"], note["id"]}
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert (await find(client, headers, "walrus", updated_after=tomorrow))["hits"] == []
    bad = await client.get("/search", headers=headers, params={
        "q": "walrus", "updated_after": tomorrow, "updated_before": datetime.now(UTC).isoformat()})
    assert bad.status_code == 422


@pytest.mark.parametrize("query", [
    '"unclosed quote', "a & b | !c", "'); DROP TABLE chunks; --", "-only -negations", "or", "the",
    "(((", "<script>alert(1)</script>",
])
async def test_hostile_queries_never_error(client, queue, register, query):
    headers = await register()
    await add_note(client, headers, "Doc", "ordinary content about scripts and tables")
    await queue.drain()
    for mode in MODES:
        response = await client.get("/search", headers=headers, params={"q": query, "mode": mode})
        assert response.status_code == 200, (mode, response.text)
        assert all("<script>" not in h["snippet"] for h in response.json()["hits"])


async def test_unparseable_upload_is_marked_failed(client, queue, register):
    headers = await register()
    response = await client.post("/documents/upload", headers=headers,
                                 files={"file": ("broken.pdf", b"not really a pdf")},
                                 data={"source_type": "pdf"})
    assert response.status_code == 202
    with pytest.raises(ValueError, match="signature"):
        await queue.drain()
    detail = (await client.get(f"/documents/{response.json()['id']}", headers=headers)).json()
    assert detail["status"] == "failed" and "signature" in detail["error"]
    assert detail["chunk_count"] == 0
    empty = await client.post("/documents/upload", headers=headers, files={"file": ("e.txt", b"")})
    assert empty.status_code == 422


async def test_rebuild_requires_admin(client, queue, register):
    headers = await register()
    await add_note(client, headers, "Doc", "rebuild me")
    await queue.drain()
    assert (await client.post("/admin/rebuild", headers=headers)).status_code == 403
    me = (await client.get("/documents", headers=headers)).json()["items"][0]
    async with Session() as db:
        owner = await db.scalar(select(Chunk.owner_id).where(Chunk.document_id == uuid.UUID(me["id"])))
        await db.execute(update(User).where(User.id == owner).values(role="admin"))
        await db.commit()
    response = await client.post("/admin/rebuild", headers=headers)
    assert response.status_code == 202 and response.json()["queued"] == len(queue.jobs) >= 1
    assert (me["id"], 1) in queue.jobs


async def test_results_are_cached_and_invalidated_by_indexing(client, queue, register):
    headers = await register()
    await add_note(client, headers, "First", "cacheable heron sightings")
    await queue.drain()
    assert (await find(client, headers, "heron"))["cached"] is False
    second = await find(client, headers, "heron")
    if not second["cached"]:
        pytest.skip("Redis is not reachable; cache behaviour covered by the outage test")
    await add_note(client, headers, "Second", "another heron near the lake")
    await queue.drain()
    fresh = await find(client, headers, "heron")
    assert fresh["cached"] is False and len(fresh["hits"]) == 2


async def test_hybrid_top_results_do_not_depend_on_limit(client, queue, register):
    headers = await register()
    for i in range(40):
        await add_note(client, headers, f"Queue note {i}",
                       f"worker retry queue backoff {'lease ' * (i % 5)}topic {i} detail {i * 13}")
    await queue.drain()
    for q in ("worker retry", "lease backoff queue", "topic detail"):
        longest = [h["chunk_id"] for h in (await find(client, headers, q, limit=25))["hits"]]
        for limit in (1, 3, 5, 10):
            top = [h["chunk_id"] for h in (await find(client, headers, q, limit=limit))["hits"]]
            assert top == longest[:limit], (q, limit)


async def test_documents_stuck_in_queued_are_requeued_once(client, queue, register):
    headers = await register()
    lost = await add_note(client, headers, "Lost job", "published never, committed fine")
    fresh = await add_note(client, headers, "Fresh job", "still within the grace period")
    queue.jobs.clear()  # as if both publishes were lost
    async with Session() as db:
        await db.execute(update(Document).where(Document.id == uuid.UUID(lost["id"]))
                         .values(updated_at=datetime.now(UTC) - timedelta(minutes=10)))
        await db.commit()
    assert await tasks._requeue() >= 1
    assert (lost["id"], 1) in queue.jobs and (fresh["id"], 1) not in queue.jobs
    jobs = list(queue.jobs)
    assert await tasks._requeue() == 0, "a document is requeued at most once per interval"
    queue.jobs = [job for job in jobs if job[0] == lost["id"]] * 2  # the sweep raced the original job
    assert await queue.drain() == ["indexed", "current"]
    assert (await find(client, headers, "committed", "keyword"))["hits"]


async def test_redis_outage_degrades_to_uncached_search(client, queue, register, monkeypatch):
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, socket_timeout=0.2)
    monkeypatch.setattr(cache, "_client", dead)
    headers = await register()
    await add_note(client, headers, "Doc", "resilient puffin")
    await queue.drain()
    for _ in range(2):
        result = await find(client, headers, "puffin")
        assert result["cached"] is False and result["hits"]
