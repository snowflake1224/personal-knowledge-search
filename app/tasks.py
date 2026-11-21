from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path

import meilisearch
import redis
from celery import Celery
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from .core import embeddings, hamming, settings, simhash
from .db import Alert, Chunk, Document, SavedSearch, Session
from .services import chunk_text, parse_content

celery = Celery("sd4", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.beat_schedule = {
    "saved-search-alerts": {"task": "app.tasks.evaluate_alerts", "schedule": 300.0},
}
celery.conf.timezone = "UTC"
celery.conf.task_acks_late = True
celery.conf.task_reject_on_worker_lost = True
celery.conf.worker_prefetch_multiplier = 1


def meili():
    return meilisearch.Client(settings.meili_url, settings.meili_master_key)


def _task_uid(task) -> int:
    uid = getattr(task, "task_uid", None)
    if uid is None and isinstance(task, dict):
        uid = task["taskUid"]
    return uid


def _ensure_chunks_index(client):
    try:
        task = client.create_index("chunks", {"primaryKey": "id"})
        client.wait_for_task(_task_uid(task), timeout_in_ms=30_000)
    except meilisearch.errors.MeilisearchApiError as exc:
        if getattr(exc, "code", None) != "index_already_exists":
            raise
    return client.index("chunks")


@celery.task(name="app.tasks.index_document", autoretry_for=(Exception,), retry_backoff=True, max_retries=4)
def index_document(document_id: str, expected_version: int | None = None):
    asyncio.run(_index_document(uuid.UUID(document_id), expected_version))


async def _index_document(document_id: uuid.UUID, expected_version: int | None = None):
    async with Session() as db:
        doc = await db.scalar(
            select(Document).where(Document.id == document_id).with_for_update()
        )
        if not doc:
            return
        if expected_version is not None and doc.version != expected_version:
            return
        try:
            data = Path(doc.blob_path).read_bytes()
            text, metadata = parse_content(data, doc.title, source_type=doc.source_type)
            doc.simhash = simhash(text)
            candidates = (await db.scalars(
                select(Document).where(Document.owner_id == doc.owner_id, Document.id != doc.id)
            )).all()
            near_duplicates = [
                {"id": str(candidate.id), "title": candidate.title,
                 "distance": hamming(doc.simhash, candidate.simhash)}
                for candidate in candidates if hamming(doc.simhash, candidate.simhash) <= 3
            ]
            parts = chunk_text(text)
            vectors = embeddings([x["content"] for x in parts])
            await db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
            records = []
            updated_at = doc.updated_at.timestamp() if doc.updated_at else datetime.now(UTC).timestamp()
            for position, (part, vector) in enumerate(zip(parts, vectors)):
                chunk = Chunk(document_id=doc.id, owner_id=doc.owner_id, version=doc.version,
                              position=position, embedding=vector, metadata_={}, **part)
                db.add(chunk)
                await db.flush()
                records.append({"id": str(chunk.id), "document_id": str(doc.id),
                                "owner_id": str(doc.owner_id), "title": doc.title,
                                "content": part["content"], "heading": part["heading"],
                                "source_type": doc.source_type, "version": doc.version,
                                "updated_at": updated_at})
            client = meili()
            index = _ensure_chunks_index(client)
            for settings_task in (
                index.update_filterable_attributes(
                    ["owner_id", "source_type", "document_id", "version", "updated_at"]
                ),
                index.update_searchable_attributes(["title", "heading", "content"]),
            ):
                client.wait_for_task(_task_uid(settings_task), timeout_in_ms=30_000)
            # Chunk ids change on each version, so remove the previous lexical projection first.
            # Meilisearch executes tasks for an index in enqueue order, making this retry-safe.
            projection_task = index.delete_documents(filter=f'document_id = "{doc.id}"')
            if records:
                projection_task = index.add_documents(records, primary_key="id")
            client.wait_for_task(_task_uid(projection_task), timeout_in_ms=30_000)
            doc.metadata_ = {**doc.metadata_, "parser": metadata, "near_duplicates": near_duplicates}
            doc.status = "ready"
            doc.error = None
            _invalidate_owner_cache(str(doc.owner_id))
        except Exception as exc:
            doc.status = "failed"
            doc.error = str(exc)[:2000]
            raise
        finally:
            await db.commit()


@celery.task(
    name="app.tasks.delete_from_index",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=4,
)
def delete_from_index(document_id: str, owner_id: str):
    client = meili()
    try:
        task = client.index("chunks").delete_documents(
            filter=f'owner_id = "{owner_id}" AND document_id = "{document_id}"'
        )
        client.wait_for_task(_task_uid(task), timeout_in_ms=30_000)
    except meilisearch.errors.MeilisearchApiError as exc:
        if exc.code != "index_not_found":
            raise
    _invalidate_owner_cache(owner_id)


def _invalidate_owner_cache(owner_id: str):
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        cursor = 0
        while True:
            cursor, keys = client.scan(cursor=cursor, match=f"search:{owner_id}:*", count=250)
            if keys:
                client.delete(*keys)
            if cursor == 0:
                break
    except redis.RedisError:
        # Search entries expire after 60 seconds; cache failure must not fail durable indexing.
        pass
    finally:
        client.close()


@celery.task(name="app.tasks.evaluate_alerts")
def evaluate_alerts():
    asyncio.run(_evaluate_alerts())


async def _evaluate_alerts():
    async with Session() as db:
        searches = (await db.scalars(select(SavedSearch).where(SavedSearch.alerts_enabled))).all()
        for saved in searches:
            cutoff = datetime.now(UTC)
            stmt = select(Document).where(Document.owner_id == saved.owner_id, Document.status == "ready")
            source_types = saved.filters.get("source_type", []) if saved.filters else []
            if source_types:
                stmt = stmt.where(Document.source_type.in_(source_types))
            updated_after = saved.filters.get("updated_after") if saved.filters else None
            updated_before = saved.filters.get("updated_before") if saved.filters else None
            if updated_after:
                stmt = stmt.where(
                    Document.updated_at >= datetime.fromisoformat(
                        updated_after.replace("Z", "+00:00")
                    )
                )
            if updated_before:
                stmt = stmt.where(
                    Document.updated_at <= datetime.fromisoformat(
                        updated_before.replace("Z", "+00:00")
                    )
                )
            if saved.last_alerted_at:
                stmt = stmt.where(Document.updated_at > saved.last_alerted_at)
            stmt = stmt.where(Document.updated_at <= cutoff)
            documents = (await db.scalars(stmt)).all()
            for doc in documents:
                hit = meili().index("chunks").search(
                    saved.query,
                    {
                        "filter": (
                            f'owner_id = "{saved.owner_id}" AND document_id = "{doc.id}"'
                        ),
                        "limit": 1,
                    },
                )
                if hit.get("hits"):
                    await db.execute(
                        insert(Alert)
                        .values(
                            owner_id=saved.owner_id,
                            saved_search_id=saved.id,
                            document_id=doc.id,
                            message=f'New match in "{doc.title}"',
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_alert_search_document"
                        )
                    )
            saved.last_alerted_at = cutoff
        await db.commit()
