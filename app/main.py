from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

import meilisearch
import redis.asyncio as redis
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .core import embeddings, hamming, settings, sha256, simhash
from .db import Alert, Chunk, Document, SavedSearch, User, session
from .services import cache_key, highlight, reciprocal_rank_fusion
from .tasks import delete_from_index, index_document, meili

app = FastAPI(title="SD-4 Personal Knowledge Search", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.mount("/metrics", make_asgi_app())
oauth = OAuth2PasswordBearer(tokenUrl="/auth/token")
passwords = CryptContext(schemes=["bcrypt"], deprecated="auto")
cache = redis.from_url(settings.redis_url, decode_responses=True)
REQUESTS = Counter(
    "sd4_http_requests_total", "HTTP requests", ("method", "path", "status")
)
LATENCY = Histogram(
    "sd4_http_request_duration_seconds", "HTTP request latency", ("method", "path")
)
SourceType = Literal["file", "markdown", "pdf", "bookmark", "text", "code", "note"]


@app.middleware("http")
async def observe_requests(request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        path = getattr(request.scope.get("route"), "path", "unmatched")
        REQUESTS.labels(request.method, path, 500).inc()
        LATENCY.labels(request.method, path).observe(time.perf_counter() - started)
        raise
    path = getattr(request.scope.get("route"), "path", "unmatched")
    REQUESTS.labels(request.method, path, response.status_code).inc()
    LATENCY.labels(request.method, path).observe(time.perf_counter() - started)
    return response


class Register(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=256)


class Note(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    content: str = Field(min_length=1, max_length=10_000_000)
    source_type: Literal["note", "text", "markdown", "code"] = "note"


class SavedSearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_type: list[SourceType] = Field(default_factory=list)
    updated_after: datetime | None = None
    updated_before: datetime | None = None

    @model_validator(mode="after")
    def dates_are_ordered(self):
        if self.updated_after and self.updated_after.tzinfo is None:
            self.updated_after = self.updated_after.replace(tzinfo=UTC)
        if self.updated_before and self.updated_before.tzinfo is None:
            self.updated_before = self.updated_before.replace(tzinfo=UTC)
        if (
            self.updated_after
            and self.updated_before
            and self.updated_after > self.updated_before
        ):
            raise ValueError("updated_after must not be later than updated_before")
        return self


class SavedSearchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=500)
    filters: SavedSearchFilters = Field(default_factory=SavedSearchFilters)
    alerts_enabled: bool = False


def token_for(user: User) -> str:
    payload = {"sub": str(user.id), "role": user.role, "exp": datetime.now(UTC) + timedelta(hours=12)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


async def current_user(token: Annotated[str, Depends(oauth)], db: AsyncSession = Depends(session)) -> User:
    try:
        user_id = uuid.UUID(jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(401, "Invalid or expired token")
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(401, "User not found")
    return user


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/auth/register", status_code=201)
async def register(body: Register, db: AsyncSession = Depends(session)):
    if len(body.password.encode("utf-8")) > 72:
        raise HTTPException(422, "Password must be at most 72 UTF-8 bytes")
    if await db.scalar(select(User).where(func.lower(User.email) == body.email.lower())):
        raise HTTPException(409, "Email already registered")
    user = User(email=body.email.lower(), password_hash=passwords.hash(body.password))
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Email already registered")
    return {"access_token": token_for(user), "token_type": "bearer"}


@app.post("/auth/token")
async def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], db: AsyncSession = Depends(session)):
    user = await db.scalar(select(User).where(func.lower(User.email) == form.username.lower()))
    if (
        len(form.password.encode("utf-8")) > 72
        or not user
        or not passwords.verify(form.password, user.password_hash)
    ):
        raise HTTPException(401, "Invalid credentials")
    return {"access_token": token_for(user), "token_type": "bearer"}


async def ingest(data: bytes, title: str, source_type: str, source_uri: str | None,
                 user: User, db: AsyncSession) -> Document:
    if not data:
        raise HTTPException(422, "Document is empty")
    digest, fingerprint = sha256(data), simhash(data.decode("utf-8", errors="ignore"))
    exact = await db.scalar(select(Document).where(Document.owner_id == user.id, Document.sha256 == digest))
    if exact:
        raise HTTPException(409, detail={"reason": "exact_duplicate", "document_id": str(exact.id)})
    nearby = (await db.scalars(select(Document).where(Document.owner_id == user.id))).all()
    matches = [{"id": str(x.id), "title": x.title, "distance": hamming(fingerprint, x.simhash)}
               for x in nearby if hamming(fingerprint, x.simhash) <= 3]
    document_id = uuid.uuid4()
    path = Path(settings.blob_dir) / str(user.id) / f"{document_id}.blob"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    doc = Document(id=document_id, owner_id=user.id, title=title, source_type=source_type,
                   source_uri=source_uri, blob_path=str(path), sha256=digest, simhash=fingerprint,
                   metadata_={"near_duplicates": matches})
    db.add(doc)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        path.unlink(missing_ok=True)
        raise HTTPException(409, detail={"reason": "exact_duplicate"})
    index_document.delay(str(doc.id), doc.version)
    return doc


@app.post("/documents/upload", status_code=202)
async def upload(user: Annotated[User, Depends(current_user)], file: UploadFile = File(...),
                 source_type: SourceType = Form("file"),
                 source_uri: str | None = Form(None),
                 db: AsyncSession = Depends(session)):
    chunks, size = [], 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > 50 * 1024 * 1024:
            raise HTTPException(413, "Maximum upload size is 50 MiB")
        chunks.append(chunk)
    data = b"".join(chunks)
    doc = await ingest(data, file.filename or "untitled", source_type, source_uri, user, db)
    return serialize_document(doc)


@app.post("/documents/note", status_code=202)
async def create_note(body: Note, user: Annotated[User, Depends(current_user)],
                      db: AsyncSession = Depends(session)):
    doc = await ingest(body.content.encode(), body.title, body.source_type, None, user, db)
    return serialize_document(doc)


def serialize_document(doc: Document) -> dict:
    return {"id": str(doc.id), "title": doc.title, "source_type": doc.source_type,
            "source_uri": doc.source_uri, "status": doc.status, "version": doc.version,
            "metadata": doc.metadata_, "error": doc.error, "created_at": doc.created_at,
            "updated_at": doc.updated_at}


@app.get("/documents")
async def documents(user: Annotated[User, Depends(current_user)], db: AsyncSession = Depends(session)):
    rows = (await db.scalars(select(Document).where(Document.owner_id == user.id)
                             .order_by(Document.updated_at.desc()))).all()
    return [serialize_document(x) for x in rows]


@app.get("/documents/{document_id}")
async def document(document_id: uuid.UUID, user: Annotated[User, Depends(current_user)],
                   db: AsyncSession = Depends(session)):
    doc = await db.scalar(select(Document).where(
        Document.id == document_id, Document.owner_id == user.id
    ))
    if not doc:
        raise HTTPException(404, "Document not found")
    payload = serialize_document(doc)
    payload["chunk_count"] = await db.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)
    )
    return payload


@app.put("/documents/{document_id}", status_code=202)
async def update_document(document_id: uuid.UUID, body: Note,
                          user: Annotated[User, Depends(current_user)],
                          db: AsyncSession = Depends(session)):
    doc = await db.scalar(select(Document).where(Document.id == document_id, Document.owner_id == user.id))
    if not doc:
        raise HTTPException(404, "Document not found")
    data = body.content.encode()
    digest = sha256(data)
    if digest == doc.sha256:
        raise HTTPException(409, detail={"reason": "unchanged_content"})
    duplicate = await db.scalar(
        select(Document).where(
            Document.owner_id == user.id,
            Document.id != doc.id,
            Document.sha256 == digest,
        )
    )
    if duplicate:
        raise HTTPException(
            409, detail={"reason": "exact_duplicate", "document_id": str(duplicate.id)}
        )
    doc.title, doc.source_type = body.title, body.source_type
    old_blob = Path(doc.blob_path)
    doc.version, doc.sha256 = doc.version + 1, digest
    doc.simhash, doc.status, doc.error = simhash(body.content), "queued", None
    blob_path = old_blob.with_name(f"{doc.id}-v{doc.version}.blob")
    temporary = blob_path.with_suffix(".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, blob_path)
    doc.blob_path = str(blob_path)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        blob_path.unlink(missing_ok=True)
        raise
    old_blob.unlink(missing_ok=True)
    index_document.delay(str(doc.id), doc.version)
    return serialize_document(doc)


@app.post("/documents/{document_id}/versions", status_code=202)
async def upload_document_version(
    document_id: uuid.UUID,
    user: Annotated[User, Depends(current_user)],
    file: UploadFile = File(...),
    source_type: SourceType = Form("file"),
    source_uri: str | None = Form(None),
    db: AsyncSession = Depends(session),
):
    doc = await db.scalar(select(Document).where(
        Document.id == document_id, Document.owner_id == user.id
    ))
    if not doc:
        raise HTTPException(404, "Document not found")
    chunks, size = [], 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > 50 * 1024 * 1024:
            raise HTTPException(413, "Maximum upload size is 50 MiB")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(422, "Document is empty")
    digest = sha256(data)
    if digest == doc.sha256:
        raise HTTPException(409, detail={"reason": "unchanged_content"})
    duplicate = await db.scalar(select(Document).where(
        Document.owner_id == user.id, Document.id != doc.id, Document.sha256 == digest
    ))
    if duplicate:
        raise HTTPException(
            409, detail={"reason": "exact_duplicate", "document_id": str(duplicate.id)}
        )
    old_blob = Path(doc.blob_path)
    doc.title = file.filename or doc.title
    doc.source_type, doc.source_uri = source_type, source_uri
    doc.version, doc.sha256 = doc.version + 1, digest
    doc.simhash, doc.status, doc.error = simhash(data.decode(errors="ignore")), "queued", None
    blob_path = old_blob.with_name(f"{doc.id}-v{doc.version}.blob")
    temporary = blob_path.with_suffix(".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, blob_path)
    doc.blob_path = str(blob_path)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        blob_path.unlink(missing_ok=True)
        raise
    old_blob.unlink(missing_ok=True)
    index_document.delay(str(doc.id), doc.version)
    return serialize_document(doc)


@app.post("/documents/{document_id}/reindex", status_code=202)
async def reindex_document(document_id: uuid.UUID,
                           user: Annotated[User, Depends(current_user)],
                           db: AsyncSession = Depends(session)):
    doc = await db.scalar(select(Document).where(
        Document.id == document_id, Document.owner_id == user.id
    ))
    if not doc:
        raise HTTPException(404, "Document not found")
    doc.status, doc.error = "queued", None
    await db.commit()
    index_document.delay(str(doc.id), doc.version)
    return serialize_document(doc)


@app.delete("/documents/{document_id}", status_code=204)
async def remove_document(document_id: uuid.UUID, user: Annotated[User, Depends(current_user)],
                          db: AsyncSession = Depends(session)):
    doc = await db.scalar(select(Document).where(Document.id == document_id, Document.owner_id == user.id))
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.blob_path:
        Path(doc.blob_path).unlink(missing_ok=True)
    await db.delete(doc)
    await db.commit()
    delete_from_index.delay(str(document_id), str(user.id))


@app.get("/search")
async def search(q: Annotated[str, Query(min_length=1, max_length=500)],
                 user: Annotated[User, Depends(current_user)],
                 mode: Literal["keyword", "semantic", "hybrid"] = "hybrid",
                 source_type: list[SourceType] = Query(default=[]),
                 updated_after: datetime | None = None,
                 updated_before: datetime | None = None,
                 limit: int = Query(20, ge=1, le=100),
                 db: AsyncSession = Depends(session)):
    if updated_after and updated_after.tzinfo is None:
        updated_after = updated_after.replace(tzinfo=UTC)
    if updated_before and updated_before.tzinfo is None:
        updated_before = updated_before.replace(tzinfo=UTC)
    if updated_after and updated_before and updated_after > updated_before:
        raise HTTPException(422, "updated_after must not be later than updated_before")
    filters = {"source_type": sorted(source_type), "updated_after": updated_after,
               "updated_before": updated_before}
    key = cache_key(str(user.id), q, mode, filters)
    if cached := await cache.get(key):
        payload = json.loads(cached)
        payload["cached"] = True
        return payload
    keyword_hits, semantic_hits, details = [], [], {}
    if mode in {"keyword", "hybrid"}:
        clauses = [f'owner_id = "{user.id}"'] + (
            ["source_type IN [" + ",".join(f'"{x}"' for x in source_type) + "]"] if source_type else [])
        if updated_after:
            clauses.append(f"updated_at >= {updated_after.timestamp()}")
        if updated_before:
            clauses.append(f"updated_at <= {updated_before.timestamp()}")
        try:
            result = meili().index("chunks").search(
                q,
                {
                    "filter": " AND ".join(clauses),
                    "limit": limit * 3,
                },
            )
        except meilisearch.errors.MeilisearchApiError as exc:
            if exc.code != "index_not_found":
                raise HTTPException(503, "Keyword search is unavailable")
            result = {"hits": []}
        for hit in result.get("hits", []):
            keyword_hits.append(hit["id"])
            details[hit["id"]] = hit
    if mode in {"semantic", "hybrid"}:
        distance = Chunk.embedding.cosine_distance(embeddings([q])[0]).label("distance")
        stmt = (select(Chunk, Document, distance).join(Document)
                .where(
                    Chunk.owner_id == user.id,
                    Document.owner_id == user.id,
                    Document.status == "ready",
                ))
        if source_type:
            stmt = stmt.where(Document.source_type.in_(source_type))
        if updated_after:
            stmt = stmt.where(Document.updated_at >= updated_after)
        if updated_before:
            stmt = stmt.where(Document.updated_at <= updated_before)
        for chunk, doc, score in (await db.execute(stmt.order_by(distance).limit(limit * 3))).all():
            cid = str(chunk.id)
            semantic_hits.append(cid)
            details.setdefault(cid, {"id": cid, "document_id": str(doc.id), "title": doc.title,
                                    "content": chunk.content, "heading": chunk.heading,
                                    "source_type": doc.source_type})
            details[cid]["semantic_distance"] = float(score)
    ranking = keyword_hits if mode == "keyword" else semantic_hits
    scores = {cid: 1 / rank for rank, cid in enumerate(ranking, 1)}
    if mode == "hybrid":
        fused = reciprocal_rank_fusion([keyword_hits, semantic_hits])
        ranking, scores = [x[0] for x in fused], dict(fused)
    hits = []
    for cid in ranking[:limit]:
        hit = details[cid]
        hits.append({"chunk_id": cid, "document_id": hit["document_id"], "title": hit["title"],
                     "source_type": hit.get("source_type"), "heading": hit.get("heading"),
                     "snippet": highlight(hit.get("content", ""), q),
                     "score": scores[cid]})
    payload = {"query": q, "mode": mode, "hits": hits, "cached": False}
    await cache.setex(key, 60, json.dumps(payload, default=str))
    return payload


@app.post("/saved-searches", status_code=201)
async def save_search(body: SavedSearchIn, user: Annotated[User, Depends(current_user)],
                      db: AsyncSession = Depends(session)):
    payload = body.model_dump()
    payload["filters"] = body.filters.model_dump(mode="json", exclude_none=True)
    saved = SavedSearch(owner_id=user.id, **payload)
    db.add(saved)
    await db.commit()
    return {"id": str(saved.id), **payload}


@app.get("/saved-searches")
async def saved_searches(user: Annotated[User, Depends(current_user)], db: AsyncSession = Depends(session)):
    rows = (await db.scalars(select(SavedSearch).where(SavedSearch.owner_id == user.id))).all()
    return [{"id": str(x.id), "name": x.name, "query": x.query, "filters": x.filters,
             "alerts_enabled": x.alerts_enabled} for x in rows]


@app.delete("/saved-searches/{saved_search_id}", status_code=204)
async def remove_saved_search(
    saved_search_id: uuid.UUID,
    user: Annotated[User, Depends(current_user)],
    db: AsyncSession = Depends(session),
):
    saved = await db.scalar(
        select(SavedSearch).where(
            SavedSearch.id == saved_search_id, SavedSearch.owner_id == user.id
        )
    )
    if not saved:
        raise HTTPException(404, "Saved search not found")
    await db.delete(saved)
    await db.commit()


@app.get("/alerts")
async def alerts(user: Annotated[User, Depends(current_user)], db: AsyncSession = Depends(session)):
    rows = (await db.scalars(select(Alert).where(Alert.owner_id == user.id)
                             .order_by(Alert.created_at.desc()).limit(100))).all()
    return [{"id": str(x.id), "message": x.message, "read": bool(x.read_at),
             "created_at": x.created_at} for x in rows]


@app.post("/alerts/{alert_id}/read", status_code=204)
async def mark_alert_read(
    alert_id: uuid.UUID,
    user: Annotated[User, Depends(current_user)],
    db: AsyncSession = Depends(session),
):
    alert = await db.scalar(
        select(Alert).where(Alert.id == alert_id, Alert.owner_id == user.id)
    )
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.read_at = datetime.now(UTC)
    await db.commit()


@app.post("/admin/rebuild", status_code=202)
async def rebuild(user: Annotated[User, Depends(current_user)], db: AsyncSession = Depends(session)):
    if user.role != "admin":
        raise HTTPException(403, "Admin role required")
    docs = (await db.scalars(select(Document))).all()
    try:
        client = meili()
        task = client.delete_index("chunks")
        task_uid = getattr(task, "task_uid", None)
        if task_uid is None and isinstance(task, dict):
            task_uid = task["taskUid"]
        client.wait_for_task(task_uid, timeout_in_ms=30_000)
    except meilisearch.errors.MeilisearchApiError as exc:
        if exc.code != "index_not_found":
            raise HTTPException(503, "Unable to reset search index")
    for doc in docs:
        doc.status = "queued"
    await db.commit()
    for doc in docs:
        index_document.delay(str(doc.id), doc.version)
    return {"queued": len(docs)}
