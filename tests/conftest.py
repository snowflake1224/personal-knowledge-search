"""Integration fixtures: a throwaway Postgres database, the real FastAPI app and an in-process queue."""
import os
import tempfile
import uuid

import pytest

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://sd4:sd4-local-only@localhost:45432/sd4_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("REDIS_URL", "redis://localhost:46379/15")
os.environ["DETERMINISTIC_EMBEDDINGS"] = "true"
# Fixtures bulk-insert documents; the rate-limit tests set their own low limits.
os.environ["RATE_LIMIT_SEARCH_PER_MINUTE"] = "100000"
os.environ["RATE_LIMIT_WRITES_PER_MINUTE"] = "100000"
os.environ["BLOB_DIR"] = tempfile.mkdtemp(prefix="sd4-blobs-")

import asyncpg
import httpx

from app import tasks
from app.db import create_schema, engine
from app.main import app


async def _recreate_database() -> None:
    url = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
    admin_url, name = url.rsplit("/", 1)
    conn = await asyncpg.connect(f"{admin_url}/postgres")
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
async def database():
    await _recreate_database()
    await create_schema(engine)
    yield
    await engine.dispose()


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Queue:
    """Stands in for the Celery broker: records published ids, then runs the real task body."""

    def __init__(self):
        self.jobs: list[tuple[str, int | None]] = []

    def delay(self, document_id: str, expected_version: int | None = None):
        self.jobs.append((document_id, expected_version))

    async def drain(self) -> list[str]:
        jobs, self.jobs = self.jobs, []
        return [await tasks._run(uuid.UUID(doc_id), version) for doc_id, version in jobs]


@pytest.fixture
def queue(monkeypatch):
    q = Queue()
    monkeypatch.setattr("app.main.index_document.delay", q.delay)
    return q


@pytest.fixture
def register(client):
    async def make() -> dict[str, str]:
        email = f"user-{uuid.uuid4().hex[:12]}@example.test"
        response = await client.post("/auth/register", json={"email": email, "password": "long-password-1"})
        assert response.status_code == 201, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return make
