from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import secrets
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

import redis
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import cache, events, ratelimit
from .core import hamming, settings, sha256, simhash
from .db import Chunk, Document, RefreshToken, User, session
from .search import Filters
from .search import search as run_search
from .services import cache_key, highlight
from .tasks import index_document

app = FastAPI(title="Personal Knowledge Search", version="2.1.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["X-Request-ID", "Retry-After"])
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
Status = Literal["queued", "ready", "failed"]
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SEARCH_CACHE_SECONDS = 60
REFRESH_COOKIE = "sd4_refresh"
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

log = logging.getLogger("sd4.api")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


@app.middleware("http")
async def observe_requests(request: Request, call_next):
    """Request id, Prometheus metrics and one JSON log line per request."""
    request_id = request.headers.get("x-request-id", "")
    if not REQUEST_ID.fullmatch(request_id):
        request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        path = getattr(request.scope.get("route"), "path", "unmatched")
        elapsed = time.perf_counter() - started
        REQUESTS.labels(request.method, path, status).inc()
        LATENCY.labels(request.method, path).observe(elapsed)
        log.info(json.dumps({"event": "request", "request_id": request_id, "method": request.method,
                             "path": path, "status": status, "duration_ms": round(elapsed * 1000, 1)}))


class Register(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=256)


class Note(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    content: str = Field(min_length=1, max_length=10_000_000)
    source_type: Literal["note", "text", "markdown", "code"] = "note"


def access_token_for(user: User) -> str:
    expires = datetime.now(UTC) + timedelta(minutes=settings.access_token_minutes)
    payload = {"sub": str(user.id), "role": user.role, "type": "access", "exp": expires}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


async def start_session(user: User, db: AsyncSession, response: Response,
                        family_id: uuid.UUID | None = None) -> dict:
    """Short-lived access token in the body; rotating refresh token in an httpOnly cookie."""
    raw = secrets.token_urlsafe(32)
    db.add(RefreshToken(
        user_id=user.id, family_id=family_id or uuid.uuid4(), token_hash=sha256(raw.encode()),
        expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_days),
    ))
    await db.commit()
    response.set_cookie(
        REFRESH_COOKIE, raw, max_age=settings.refresh_token_days * 86400, path="/auth",
        httponly=True, secure=settings.refresh_cookie_secure, samesite=settings.refresh_cookie_samesite,
    )
    return {"access_token": access_token_for(user), "token_type": "bearer",
            "expires_in": settings.access_token_minutes * 60}


def session_ended(detail: str) -> JSONResponse:
    response = JSONResponse({"detail": detail}, status_code=401)
    response.delete_cookie(REFRESH_COOKIE, path="/auth")
    return response


async def current_user(token: Annotated[str, Depends(oauth)], db: AsyncSession = Depends(session)) -> User:
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        if claims.get("type") != "access":
            raise ValueError("not an access token")
        user_id = uuid.UUID(claims["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(401, "Invalid or expired token")
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(401, "User not found")
    return user


def rate_limited(scope: Literal["search", "writes"]):
    """Per-user limit; the limit is read per request so it can be changed without a restart."""
    async def dependency(user: Annotated[User, Depends(current_user)]) -> User:
        await ratelimit.hit(scope, str(user.id), getattr(settings, f"rate_limit_{scope}_per_minute"))
        return user
    return dependency


CurrentUser = Annotated[User, Depends(current_user)]
SearchUser = Annotated[User, Depends(rate_limited("search"))]
WriteUser = Annotated[User, Depends(rate_limited("writes"))]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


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


async def announce_queued(doc: Document) -> None:
    """Live clients (other tabs too) see the document go back to `queued` before the worker starts."""
    await events.publish(cache._client, str(doc.owner_id),
                         {"document_id": str(doc.id), "version": doc.version, "stage": "queued"})


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/auth/register", status_code=201)
async def register(body: Register, response: Response, db: AsyncSession = Depends(session)):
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
    return await start_session(user, db, response)


@app.post("/auth/token")
async def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], request: Request,
                response: Response, db: AsyncSession = Depends(session)):
    # Keyed by address and account: slows password guessing without letting one client lock
    # an account for everyone.
    await ratelimit.hit("login", f"{client_ip(request)}:{form.username.lower()}",
                        settings.rate_limit_login_per_minute)
    user = await db.scalar(select(User).where(func.lower(User.email) == form.username.lower()))
    if (
        len(form.password.encode("utf-8")) > 72
        or not user
        or not passwords.verify(form.password, user.password_hash)
    ):
        raise HTTPException(401, "Invalid credentials")
    return await start_session(user, db, response)


@app.post("/auth/refresh")
async def refresh(request: Request, response: Response, db: AsyncSession = Depends(session)):
    raw = request.cookies.get(REFRESH_COOKIE)
    if not raw:
        return session_ended("No session")
    now = datetime.now(UTC)
    # The row lock makes two concurrent refreshes with the same token take turns: the second one
    # sees a revoked token.
    token = await db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == sha256(raw.encode())).with_for_update()
    )
    if not token or token.expires_at <= now:
        return session_ended("Session expired")
    if token.revoked_at is not None:
        # A rotated token came back: someone kept a copy. End every session in the family.
        await db.execute(update(RefreshToken)
                         .where(RefreshToken.family_id == token.family_id,
                                RefreshToken.revoked_at.is_(None))
                         .values(revoked_at=now))
        await db.commit()
        return session_ended("Session revoked")
    token.revoked_at = now
    user = await db.get(User, token.user_id)
    if not user:
        await db.commit()
        return session_ended("User not found")
    return await start_session(user, db, response, family_id=token.family_id)


@app.post("/auth/logout", status_code=204)
async def logout(request: Request, db: AsyncSession = Depends(session)):
    if raw := request.cookies.get(REFRESH_COOKIE):
        family = await db.scalar(
            select(RefreshToken.family_id).where(RefreshToken.token_hash == sha256(raw.encode()))
        )
        if family:
            await db.execute(update(RefreshToken)
                             .where(RefreshToken.family_id == family, RefreshToken.revoked_at.is_(None))
                             .values(revoked_at=datetime.now(UTC)))
            await db.commit()
    response = Response(status_code=204)
    response.delete_cookie(REFRESH_COOKIE, path="/auth")
    return response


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
    await announce_queued(doc)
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
    await announce_queued(doc)
    index_document.delay(str(doc.id), doc.version)
    return doc


@app.post("/documents/upload", status_code=202)
async def upload(user: WriteUser, file: UploadFile = File(...),
                 source_type: SourceType = Form("file"),
                 source_uri: str | None = Form(None),
                 db: AsyncSession = Depends(session)):
    data = await read_upload(file)
    doc = await ingest(data, file.filename or "untitled", source_type, source_uri, user, db)
    return serialize_document(doc)


@app.post("/documents/note", status_code=202)
async def create_note(body: Note, user: WriteUser, db: AsyncSession = Depends(session)):
    doc = await ingest(body.content.encode(), body.title, body.source_type, None, user, db)
    return serialize_document(doc)


def serialize_document(doc: Document) -> dict:
    return {"id": str(doc.id), "title": doc.title, "source_type": doc.source_type,
            "source_uri": doc.source_uri, "status": doc.status, "version": doc.version,
            "metadata": doc.metadata_, "error": doc.error, "created_at": doc.created_at,
            "updated_at": doc.updated_at}


def encode_cursor(doc: Document) -> str:
    raw = json.dumps({"created_at": doc.created_at.isoformat(), "id": str(doc.id)})
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        return datetime.fromisoformat(raw["created_at"]), uuid.UUID(raw["id"])
    except (binascii.Error, json.JSONDecodeError, KeyError, TypeError, ValueError):
        raise HTTPException(422, "Invalid cursor")


@app.get("/documents")
async def documents(user: CurrentUser,
                    limit: int = Query(50, ge=1, le=100),
                    cursor: str | None = Query(None, max_length=512),
                    status: Status | None = None,
                    q: str | None = Query(None, max_length=200),
                    db: AsyncSession = Depends(session)):
    """
    Newest first, keyset-paginated on (created_at, id). `updated_at` would be the wrong key: it
    changes while the worker indexes, so rows would move between pages mid-scroll. The id breaks
    ties between documents created in one transaction, which share `created_at`.
    """
    stmt = select(Document).where(Document.owner_id == user.id)
    if status:
        stmt = stmt.where(Document.status == status)
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(Document.title.ilike(pattern, escape="\\"))
    if cursor:
        created_at, last_id = decode_cursor(cursor)
        stmt = stmt.where(tuple_(Document.created_at, Document.id) < tuple_(created_at, last_id))
    rows = (await db.scalars(
        stmt.order_by(Document.created_at.desc(), Document.id.desc()).limit(limit + 1)
    )).all()
    page = rows[:limit]
    return {"items": [serialize_document(x) for x in page],
            "next_cursor": encode_cursor(page[-1]) if len(rows) > limit else None}


@app.get("/documents/stats")
async def document_stats(user: CurrentUser, db: AsyncSession = Depends(session)):
    rows = (await db.execute(
        select(Document.status, Document.source_type, func.count())
        .where(Document.owner_id == user.id)
        .group_by(Document.status, Document.source_type)
    )).all()
    by_status: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for status, source_type, count in rows:
        by_status[status] = by_status.get(status, 0) + count
        by_source[source_type] = by_source.get(source_type, 0) + count
    return {"total": sum(by_status.values()), "by_status": by_status, "by_source": by_source}


@app.get("/documents/{document_id}")
async def document(document_id: uuid.UUID, user: CurrentUser, db: AsyncSession = Depends(session)):
    doc = await owned_document(db, document_id, user)
    payload = serialize_document(doc)
    payload["chunk_count"] = await db.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)
    )
    return payload


@app.put("/documents/{document_id}", status_code=202)
async def update_document(document_id: uuid.UUID, body: Note, user: WriteUser,
                          db: AsyncSession = Depends(session)):
    doc = await owned_document(db, document_id, user)
    doc.title, doc.source_type = body.title, body.source_type
    return serialize_document(await replace_content(doc, body.content.encode(), user, db))


@app.post("/documents/{document_id}/versions", status_code=202)
async def upload_document_version(
    document_id: uuid.UUID,
    user: WriteUser,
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
async def reindex_document(document_id: uuid.UUID, user: WriteUser,
                           db: AsyncSession = Depends(session)):
    doc = await owned_document(db, document_id, user)
    doc.status, doc.error = "queued", None
    await db.commit()
    await announce_queued(doc)
    index_document.delay(str(doc.id), doc.version)
    return serialize_document(doc)


@app.delete("/documents/{document_id}", status_code=204)
async def remove_document(document_id: uuid.UUID, user: CurrentUser,
                          db: AsyncSession = Depends(session)):
    """Chunks (text, vectors, full-text index) cascade with the row, so search forgets the
    document in the same transaction."""
    doc = await owned_document(db, document_id, user)
    blob = Path(doc.blob_path) if doc.blob_path else None
    version = doc.version
    await db.delete(doc)
    await db.commit()
    if blob:
        blob.unlink(missing_ok=True)
    await cache.invalidate_owner(str(user.id))
    await events.publish(cache._client, str(user.id),
                         {"document_id": str(document_id), "version": version, "stage": "deleted"})


@app.get("/events")
async def live_events(request: Request, user: CurrentUser):
    """
    Server-Sent Events with this user's indexing progress. The browser reads it with `fetch` so the
    token travels in the Authorization header, never in a URL (which would end up in access logs).
    """
    try:
        subscription = await events.subscribe(str(user.id))
    except (redis.RedisError, OSError):
        raise HTTPException(503, "Live updates are unavailable")
    return StreamingResponse(
        subscription.frames(request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/search")
async def search(q: Annotated[str, Query(min_length=1, max_length=500)],
                 user: SearchUser,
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
async def rebuild(user: CurrentUser, db: AsyncSession = Depends(session)):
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
