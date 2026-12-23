from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import cache
from .core import hamming, settings, sha256, simhash
from .db import Chunk, Document, User, session
from .search import Filters
from .search import search as run_search
from .services import cache_key, highlight
from .tasks import index_document

app = FastAPI(title="Personal Knowledge Search", version="2.0.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.mount("/metrics", make_asgi_app())
oauth = OAuth2PasswordBearer(tokenUrl="/auth/token")
passwords = CryptContext(schemes=["bcrypt"], deprecated="auto")
REQUESTS = Counter(
    "sd4_http_requests_total", "HTTP requests", ("method", "path", "status")
)
LATENCY = Histogram(
    "sd4_http_request_duration_seconds", "HTTP request latency", ("method", "path")
)
SourceType = Literal["file", "markdown", "pdf", "bookmark", "text", "code", "note"]
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SEARCH_CACHE_SECONDS = 60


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


async def owned_document(db: AsyncSession, document_id: uuid.UUID, user: User) -> Document:
    doc = await db.scalar(select(Document).where(Document.id == document_id, Document.owner_id == user.id))
    if not doc:
        raise HTTPException(404, "Document not found")
    return doc


async def read_upload(file: UploadFile) -> bytes:
    chunks, size = [], 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Maximum upload size is 50 MiB")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(422, "Document is empty")
    return data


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
    """Stores the bytes and a `queued` row, then publishes only the id. Postgres commits first,
    so a worker never sees a document that does not exist yet."""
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


async def replace_content(doc: Document, data: bytes, user: User, db: AsyncSession) -> Document:
    """New version: write the new blob first, commit, then delete the old blob and reindex."""
    digest = sha256(data)
    if digest == doc.sha256:
        raise HTTPException(409, detail={"reason": "unchanged_content"})
    duplicate = await db.scalar(select(Document).where(
        Document.owner_id == user.id, Document.id != doc.id, Document.sha256 == digest
    ))
    if duplicate:
        raise HTTPException(409, detail={"reason": "exact_duplicate", "document_id": str(duplicate.id)})
    old_blob = Path(doc.blob_path)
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
    return doc


@app.post("/documents/upload", status_code=202)
async def upload(user: Annotated[User, Depends(current_user)], file: UploadFile = File(...),
                 source_type: SourceType = Form("file"),
                 source_uri: str | None = Form(None),
                 db: AsyncSession = Depends(session)):
    data = await read_upload(file)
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
    doc = await owned_document(db, document_id, user)
    payload = serialize_document(doc)
    payload["chunk_count"] = await db.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)
    )
    return payload


@app.put("/documents/{document_id}", status_code=202)
async def update_document(document_id: uuid.UUID, body: Note,
                          user: Annotated[User, Depends(current_user)],
                          db: AsyncSession = Depends(session)):
    doc = await owned_document(db, document_id, user)
    doc.title, doc.source_type = body.title, body.source_type
    return serialize_document(await replace_content(doc, body.content.encode(), user, db))


@app.post("/documents/{document_id}/versions", status_code=202)
async def upload_document_version(
    document_id: uuid.UUID,
    user: Annotated[User, Depends(current_user)],
    file: UploadFile = File(...),
    source_type: SourceType = Form("file"),
    source_uri: str | None = Form(None),
    db: AsyncSession = Depends(session),
):
    doc = await owned_document(db, document_id, user)
    data = await read_upload(file)
    doc.title = file.filename or doc.title
    doc.source_type, doc.source_uri = source_type, source_uri
    return serialize_document(await replace_content(doc, data, user, db))


@app.post("/documents/{document_id}/reindex", status_code=202)
async def reindex_document(document_id: uuid.UUID,
                           user: Annotated[User, Depends(current_user)],
                           db: AsyncSession = Depends(session)):
    doc = await owned_document(db, document_id, user)
    doc.status, doc.error = "queued", None
    await db.commit()
    index_document.delay(str(doc.id), doc.version)
    return serialize_document(doc)


@app.delete("/documents/{document_id}", status_code=204)
async def remove_document(document_id: uuid.UUID, user: Annotated[User, Depends(current_user)],
                          db: AsyncSession = Depends(session)):
    """Chunks (text, vectors, full-text index) cascade with the row, so search forgets the
    document in the same transaction."""
    doc = await owned_document(db, document_id, user)
    blob = Path(doc.blob_path) if doc.blob_path else None
    await db.delete(doc)
    await db.commit()
    if blob:
        blob.unlink(missing_ok=True)
    await cache.invalidate_owner(str(user.id))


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
    filters = Filters(sorted(source_type), updated_after, updated_before)
    key = cache_key(str(user.id), q, mode, {**asdict(filters), "limit": limit})
    if cached := await cache.get(key):
        return {**json.loads(cached), "cached": True}
    hits = await run_search(db, user.id, q, mode, filters, limit)
    payload = {
        "query": q,
        "mode": mode,
        "hits": [
            {"chunk_id": h.chunk_id, "document_id": h.document_id, "title": h.title,
             "source_type": h.source_type, "heading": h.heading,
             "snippet": highlight(h.content, q), "score": h.score}
            for h in hits
        ],
        "cached": False,
    }
    await cache.put(key, json.dumps(payload, default=str), SEARCH_CACHE_SECONDS)
    return payload


@app.post("/admin/rebuild", status_code=202)
async def rebuild(user: Annotated[User, Depends(current_user)], db: AsyncSession = Depends(session)):
    """Re-parses every document. Needed after a chunking or embedding-model change."""
    if user.role != "admin":
        raise HTTPException(403, "Admin role required")
    docs = (await db.scalars(select(Document))).all()
    for doc in docs:
        doc.status = "queued"
    await db.commit()
    for doc in docs:
        index_document.delay(str(doc.id), doc.version)
    return {"queued": len(docs)}
