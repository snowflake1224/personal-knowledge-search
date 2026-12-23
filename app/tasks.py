from __future__ import annotations

import asyncio
import uuid

from celery import Celery
from sqlalchemy import select

from .cache import invalidate_owner_sync
from .core import settings
from .db import Document, worker_sessionmaker
from .indexing import index_document as index
from .indexing import requeue_stuck

celery = Celery("sd4", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.timezone = "UTC"
# Acknowledge only after the task finishes, so a worker crash re-delivers the document id.
celery.conf.task_acks_late = True
celery.conf.task_reject_on_worker_lost = True
celery.conf.worker_prefetch_multiplier = 1
# Run by the worker's embedded beat (`celery worker -B`).
celery.conf.beat_schedule = {
    "requeue-stuck-documents": {"task": "app.tasks.requeue_stuck_documents", "schedule": 60.0},
}


@celery.task(name="app.tasks.index_document", autoretry_for=(Exception,), retry_backoff=True, max_retries=4)
def index_document(document_id: str, expected_version: int | None = None) -> str:
    return asyncio.run(_run(uuid.UUID(document_id), expected_version))


async def _run(document_id: uuid.UUID, expected_version: int | None) -> str:
    engine, sessions = worker_sessionmaker()
    try:
        async with sessions() as db:
            outcome = await index(db, document_id, expected_version)
            owner_id = await db.scalar(select(Document.owner_id).where(Document.id == document_id))
        if owner_id:
            invalidate_owner_sync(str(owner_id))
        return outcome
    finally:
        await engine.dispose()


@celery.task(name="app.tasks.requeue_stuck_documents")
def requeue_stuck_documents() -> int:
    return asyncio.run(_requeue())


async def _requeue() -> int:
    engine, sessions = worker_sessionmaker()
    try:
        async with sessions() as db:
            stuck = await requeue_stuck(db)
    finally:
        await engine.dispose()
    for document_id, version in stuck:
        index_document.delay(str(document_id), version)
    return len(stuck)
