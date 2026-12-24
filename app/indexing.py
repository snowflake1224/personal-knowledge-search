"""Parse, chunk, embed and store one document version. Called by the Celery task and the evaluator."""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .core import embeddings, hamming, simhash
from .db import Chunk, Document
from .services import chunk_text, parse_content

Outcome = Literal["indexed", "missing", "stale", "current"]
# (owner_id, document_id, version, stage, **details) -> None. Stages: parsing, embedding, ready, failed.
Progress = Callable[..., Awaitable[Any]]


async def _no_progress(*_args: Any, **_kwargs: Any) -> None:
    return None

# A document still `queued` this long after its last change (or its last requeue) is assumed lost
# between the API's commit and its broker publish, and is published again.
REQUEUE_AFTER_SECONDS = 300
REQUEUE_STUCK = text(
    """
    UPDATE documents
    SET metadata = metadata || jsonb_build_object('requeued_at', now())
    WHERE status = 'queued'
      AND greatest(updated_at, coalesce((metadata->>'requeued_at')::timestamptz, updated_at))
          < now() - make_interval(secs => :seconds)
    RETURNING id, version
    """
)

# Title outranks the section heading, which outranks the body text.
FILL_SEARCH_VECTORS = text(
    """
    UPDATE chunks c
    SET search_vector =
          setweight(to_tsvector('english', d.title), 'A')
       || setweight(to_tsvector('english', coalesce(c.heading, '')), 'B')
       || setweight(to_tsvector('english', c.content), 'C')
    FROM documents d
    WHERE d.id = c.document_id AND c.document_id = :document_id
    """
)


async def index_document(
    db: AsyncSession,
    document_id: uuid.UUID,
    expected_version: int | None = None,
    progress: Progress = _no_progress,
) -> Outcome:
    """
    Replaces the document's chunks in one transaction, so search sees either the old version or
    the new one, never a mix. The row lock serialises two workers indexing the same document, and
    a task queued for an older version is skipped once a newer version exists.

    `progress` reports stages to live clients. The stages before `ready` are reported while the
    transaction is still open, so they describe work in progress, not committed state.
    """
    doc = await db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if not doc:
        return "missing"
    if expected_version is not None and doc.version != expected_version:
        await db.rollback()
        return "stale"
    if expected_version is not None and doc.status == "ready":
        # A requeued duplicate of a job that already finished.
        await db.rollback()
        return "current"
    version, owner, key = doc.version, str(doc.owner_id), str(doc.id)
    await progress(owner, key, version, "parsing")
    try:
        data = Path(doc.blob_path).read_bytes()
        content, parser_metadata = parse_content(data, doc.title, source_type=doc.source_type)
        doc.simhash = simhash(content)
        others = (
            await db.scalars(
                select(Document).where(Document.owner_id == doc.owner_id, Document.id != doc.id)
            )
        ).all()
        near_duplicates = [
            {"id": str(o.id), "title": o.title, "distance": hamming(doc.simhash, o.simhash)}
            for o in others
            if hamming(doc.simhash, o.simhash) <= 3
        ]
        parts = chunk_text(content)
        await progress(owner, key, version, "embedding", chunks=len(parts))
        vectors = embeddings([p["content"] for p in parts])
        await db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
        db.add_all(
            Chunk(document_id=doc.id, owner_id=doc.owner_id, version=version, position=i,
                  embedding=vector, metadata_={}, **part)
            for i, (part, vector) in enumerate(zip(parts, vectors, strict=True))
        )
        await db.flush()
        await db.execute(FILL_SEARCH_VECTORS, {"document_id": doc.id})
        doc.metadata_ = {**doc.metadata_, "parser": parser_metadata, "near_duplicates": near_duplicates}
        doc.status, doc.error = "ready", None
        await db.commit()
        await progress(owner, key, version, "ready", chunks=len(parts))
        return "indexed"
    except Exception as exc:
        # Undo the partial chunk replacement, then record the failure on the same version.
        await db.rollback()
        await db.execute(
            update(Document)
            .where(Document.id == document_id, Document.version == version)
            .values(status="failed", error=str(exc)[:2000])
        )
        await db.commit()
        await progress(owner, key, version, "failed", error=str(exc)[:500])
        raise


async def requeue_stuck(db: AsyncSession, seconds: int = REQUEUE_AFTER_SECONDS) -> list[tuple[uuid.UUID, int]]:
    """Marks documents stuck in `queued` as requeued and returns their (id, version) to publish."""
    rows = (await db.execute(REQUEUE_STUCK, {"seconds": seconds})).all()
    await db.commit()
    return [(row.id, row.version) for row in rows]
