# Personal Knowledge Search

A private, multi-user search workspace for notes, Markdown, PDFs, bookmark exports, text and source
code. You import documents, a background worker parses and indexes them, and you search them with
keyword, semantic or hybrid retrieval.

- **API:** FastAPI with async SQLAlchemy (asyncpg) and JWT authentication.
- **Indexing:** a Celery worker (Redis broker) parses, chunks and embeds documents on the CPU with
  FastEmbed `BAAI/bge-small-en-v1.5`. No paid API or GPU.
- **Search:** everything lives in PostgreSQL. Keyword search uses Postgres full-text search
  (weighted `tsvector`, GIN index). Semantic search uses pgvector (HNSW, cosine). Hybrid mode merges
  the two rankings with Reciprocal Rank Fusion.
- **UI:** Next.js and React. Live indexing status, upload progress, a paginated library, and a
  document detail panel with version upload, reindex and delete.

## Architecture

```mermaid
flowchart LR
    UI["Next.js UI"] -->|JWT| API["FastAPI"]
    API -->|commit queued row| PG[("PostgreSQL + pgvector<br/>documents, chunks,<br/>HNSW + GIN indexes")]
    API -->|write bytes| BLOB[("Blob volume")]
    API -->|publish id after commit| R[("Redis<br/>broker + search cache")]
    R --> W["Celery worker<br/>parse, chunk, embed"]
    W -->|one transaction:<br/>replace chunks, vectors, tsvector| PG
    W --> BLOB
    API -->|keyword + vector queries| PG
    API -->|60 s cache| R
```

More detail: [architecture](docs/architecture.md), [low-level design](docs/low-level-design.md),
[retrieval algorithms](docs/algorithms-and-rrf.md), [engineering FAQ](docs/engineering-faq.md),
[security](docs/security.md), [runbook](docs/runbook.md).

## Design decisions

- **One database for both indexes.** A document's text, its full-text vector and its embedding are
  rows in the same `chunks` table, replaced in one transaction. Search therefore never sees a
  document that is indexed for keywords but not for vectors, and deleting a document removes it
  from both in the same commit. Earlier versions kept a separate Meilisearch index; v2 moved keyword
  search into Postgres to remove that consistency gap.
- **Commit, then publish.** The API commits the `queued` row before publishing the document id, so a
  worker never receives an id that does not exist yet. If the publish is lost, a sweep in the
  worker (Celery beat, every minute) republishes documents still `queued` after 5 minutes, at most
  once per 5 minutes each.
- **Versioned, idempotent indexing.** Each job carries the version it was queued for. The worker
  locks the row (`SELECT ... FOR UPDATE`) and skips the job if a newer version exists, so an old job
  that runs late cannot overwrite newer content. A duplicate job for a version that is already
  `ready` is skipped. Retries rebuild the same rows.
- **Owner-filtered vector search.** HNSW returns its nearest candidates before the `owner_id`
  filter runs, so on a large shared table a user could get no results. The query enables pgvector's
  iterative scan (`hnsw.iterative_scan = strict_order`); a test forces the HNSW plan and fails
  without it.
- **Async database access inside Celery.** Each task runs `asyncio.run()`, which creates a new event
  loop. asyncpg connections belong to the loop that opened them, so each task uses its own unpooled
  engine instead of a shared pool.
- **Live indexing status.** The worker publishes `parsing`, `embedding`, `ready` and `failed` to the
  owner's Redis channel, and `GET /events` relays them as Server-Sent Events. The browser reads the
  stream with `fetch` so the token stays in a header. Events are hints, not state: Postgres is the
  record, `ready` is sent only after the commit, a reconnect refetches whatever may have changed, and
  the UI polls when the stream is down.
- **Short-lived sessions.** A 15-minute access token lives in browser memory; a rotating refresh token
  is stored hashed and sent as an `httpOnly`, `SameSite=Strict` cookie. Using a rotated token again
  revokes its whole family. Reloading the page restores the session without a stored token.
- **Keyset pagination.** `GET /documents` pages on `(created_at, id)` through a composite index. Paging
  on `updated_at` would shuffle rows while documents are being indexed.
- **Rate limits.** Fixed-window counters in Redis: 120 searches and 120 writes per user per minute,
  10 login attempts per minute per address and account. Over the limit the API answers `429` with
  `Retry-After`; if Redis is down, requests pass.
- **Traceable requests.** Every response has an `X-Request-ID`, and each request writes one JSON log
  line with the id, route, status and duration.
- **The cache is optional.** Redis errors are treated as cache misses with a 0.5 s timeout, so search
  keeps working without Redis.

## Retrieval evaluation

`scripts/evaluate.py` indexes a 30-document corpus (including deliberate look-alikes) and runs 40
labelled queries against each mode with the real embedding model. Full output:
[eval/results.md](eval/results.md).

| Mode | Recall@5 | MRR@10 | Paraphrased queries: Recall@5 | Rare identifiers: Recall@5 |
|---|---|---|---|---|
| keyword | 0.57 | 0.57 | 0.00 | 1.00 |
| semantic | 0.97 | 0.87 | 1.00 | 0.89 |
| hybrid | 1.00 | 0.90 | 1.00 | 1.00 |

Keyword search requires all terms in one chunk, so it misses every paraphrase. Semantic search
misses a rare identifier (`Retry-After`). Hybrid covers both. The evaluation also tested a looser
"any term" keyword leg for hybrid; it scored lower on paraphrases, so the stricter leg stayed. The
queries were written by the author and the set is small, so treat this as a check that the pipeline
behaves as designed, not as a benchmark.

## Run locally

```bash
cp .env.example .env        # then set JWT_SECRET
docker compose up --build
```

Open <http://localhost:43100>. API docs are at <http://localhost:48000/docs>. The first indexing job
downloads the embedding model (about 130 MB) into a persistent volume.

| Service | Host port |
| --- | ---: |
| Web | 43100 |
| API | 48000 |
| PostgreSQL | 45432 |
| Redis | 46379 |

## Tests

```bash
docker compose up -d postgres redis
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check app tests scripts
.venv/bin/pytest -q
.venv/bin/python scripts/evaluate.py        # retrieval evaluation, writes eval/results.md
```

The 45 tests run against real Postgres with pgvector and Redis. They create a throwaway `sd4_test`
database and use a deterministic hashing embedding so they need no model download. They cover:

- authentication, refresh-token rotation and replay revocation, token expiry and type
- keyset pagination, library filters and stats
- rate limits (with a pinned clock) and their behaviour without Redis
- request ids
- live indexing events (owner-only delivery, stage order, failure and delete events)
- every search mode
- stemming and title weighting
- owner isolation, including the HNSW case above
- exact and near-duplicate handling
- stale version jobs
- delete
- filters
- hostile query strings
- parser failures
- admin authorisation
- cache invalidation and Redis outages

## Features

- Import PDF, Markdown, text, code, and HTML or JSON bookmark exports (50 MiB limit), or write notes.
  The UI accepts several files at once by drag and drop, with a progress bar per upload.
- The library is paginated (`limit`, `cursor`), filterable by status and title, and summarised by
  `GET /documents/stats`.
- Exact duplicates (same bytes, same owner) are rejected with `409`. Near-duplicates (SimHash within
  3 bits) are reported, not blocked.
- Heading-aware chunks of 220 words with 35 words of overlap.
- Search filters: source type and updated-time range. Results have highlighted, HTML-escaped
  snippets.
- New versions of a document (`PUT /documents/{id}`, `POST /documents/{id}/versions`), manual
  reindex, delete, and an admin-only full rebuild.
- Request count and latency metrics at `/metrics` (Prometheus format).

## Limitations

- Blobs are on a local volume; running more than one host needs object storage.
- Publishing after commit can lose a job if the process dies between the two steps. The document
  stays `queued`, and reindex or rebuild recovers it. A transactional outbox would close the gap.
- Keyword search matches within a chunk, not across a whole document.
- Self-registration and symmetric JWT signing are for local use; see [security](docs/security.md).
- The refresh cookie is `SameSite=Strict`, which assumes the UI and API share a site.
- The frontend has no automated tests; CI builds and type-checks it. The backend tests exercise
  every endpoint the UI calls.
