"""Keyword (Postgres full-text), semantic (pgvector) and hybrid (RRF) retrieval over `chunks`."""
from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .core import embeddings
from .db import Chunk, Document
from .services import reciprocal_rank_fusion

Mode = Literal["keyword", "semantic", "hybrid"]
Match = Literal["all", "any"]
MAX_TERMS = 32
# Per-leg candidate pool for hybrid. It matches the API's maximum limit, so the fused order does not
# depend on the requested limit: the top 5 are the first 5 of the top 20.
HYBRID_CANDIDATES = 100


@dataclass
class Filters:
    source_type: list[str] = field(default_factory=list)
    updated_after: datetime | None = None
    updated_before: datetime | None = None


@dataclass
class Hit:
    chunk_id: str
    document_id: str
    title: str
    source_type: str
    heading: str | None
    content: str
    score: float


def _scoped(stmt: Select, owner_id: uuid.UUID, filters: Filters) -> Select:
    """Owner isolation and filters, applied identically to both retrieval paths."""
    stmt = stmt.join(Document, Document.id == Chunk.document_id).where(
        Chunk.owner_id == owner_id, Document.owner_id == owner_id, Document.status == "ready"
    )
    if filters.source_type:
        stmt = stmt.where(Document.source_type.in_(filters.source_type))
    if filters.updated_after:
        stmt = stmt.where(Document.updated_at >= filters.updated_after)
    if filters.updated_before:
        stmt = stmt.where(Document.updated_at <= filters.updated_before)
    return stmt


def _hit(chunk: Chunk, doc: Document, score: float) -> Hit:
    return Hit(str(chunk.id), str(doc.id), doc.title, doc.source_type, chunk.heading, chunk.content,
               float(score))


def _tsquery(query: str, match: Match):
    if match == "all":
        # websearch_to_tsquery accepts any user input (quotes, "or", "-term") without syntax errors.
        return func.websearch_to_tsquery("english", query)
    # "any": OR of the individual terms, so a chunk matching some of the words still ranks.
    terms = list(dict.fromkeys(re.findall(r"\w+", query.lower())))[:MAX_TERMS]
    tsquery = func.plainto_tsquery("english", terms[0] if terms else "")
    for term in terms[1:]:
        tsquery = tsquery.op("||")(func.plainto_tsquery("english", term))
    return tsquery


async def keyword_search(
    db: AsyncSession, owner_id: uuid.UUID, query: str, filters: Filters, limit: int,
    match: Match = "all",
) -> list[Hit]:
    tsquery = _tsquery(query, match)
    rank = func.ts_rank_cd(Chunk.search_vector, tsquery).label("rank")
    stmt = _scoped(select(Chunk, Document, rank), owner_id, filters).where(
        Chunk.search_vector.op("@@")(tsquery)
    )
    rows = (await db.execute(stmt.order_by(rank.desc(), Chunk.id).limit(limit))).all()
    return [_hit(c, d, r) for c, d, r in rows]


async def semantic_search(
    db: AsyncSession, owner_id: uuid.UUID, query: str, filters: Filters, limit: int
) -> list[Hit]:
    # The HNSW index returns its nearest candidates before the owner/source filters run. Without an
    # iterative scan, a user whose chunks are not among those candidates would get no results.
    vector = embeddings([query])[0]
    if not any(vector):
        return []  # cosine distance to a zero vector is NaN
    await db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    distance = Chunk.embedding.cosine_distance(vector).label("distance")
    stmt = _scoped(select(Chunk, Document, distance), owner_id, filters)
    # ORDER BY must be the distance alone; any tiebreaker column stops Postgres using the HNSW index.
    rows = (await db.execute(stmt.order_by(distance).limit(limit))).all()
    return [_hit(c, d, 1 - dist) for c, d, dist in rows if not math.isnan(dist)]


async def search(
    db: AsyncSession, owner_id: uuid.UUID, query: str, mode: Mode, filters: Filters, limit: int,
    hybrid_match: Match = "all",
) -> list[Hit]:
    """
    In hybrid mode each path fetches the same fixed pool (HYBRID_CANDIDATES), then RRF fuses the
    two lists. The hybrid keyword leg matches all terms by default; scripts/evaluate.py compares it
    with "any".
    """
    candidates = max(HYBRID_CANDIDATES, limit) if mode == "hybrid" else limit
    match = hybrid_match if mode == "hybrid" else "all"
    keyword = (await keyword_search(db, owner_id, query, filters, candidates, match)
               if mode != "semantic" else [])
    semantic = await semantic_search(db, owner_id, query, filters, candidates) if mode != "keyword" else []
    if mode == "keyword":
        return keyword
    if mode == "semantic":
        return semantic
    by_id = {h.chunk_id: h for h in semantic} | {h.chunk_id: h for h in keyword}
    fused = reciprocal_rank_fusion([[h.chunk_id for h in keyword], [h.chunk_id for h in semantic]])
    hits = []
    for chunk_id, score in fused[:limit]:
        hit = by_id[chunk_id]
        hits.append(Hit(**{**hit.__dict__, "score": score}))
    return hits
