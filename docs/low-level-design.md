# Low-level design

## Modules

| Module | Contents |
|---|---|
| `app/main.py` | HTTP routes, access and refresh tokens, ownership checks, ingestion, version replacement, keyset-paginated library, search endpoint, `/events` stream, request-id, metrics and logging middleware |
| `app/events.py` | Redis pub/sub for indexing progress: `Publisher` (worker side), `subscribe` and `Subscription.frames` (the SSE body) |
| `app/ratelimit.py` | Fixed-window per-user and per-address limits in Redis |
| `app/indexing.py` | `index_document(db, id, expected_version, progress)`: lock, parse, chunk, embed, replace chunks, fill `tsvector`, mark ready or failed, report stages; `requeue_stuck`: find documents stuck in `queued` |
| `app/search.py` | `keyword_search`, `semantic_search`, `search` (hybrid fusion), shared owner and filter scoping |
| `app/tasks.py` | Celery app, the `index_document` task wrapper and the beat-scheduled `requeue_stuck_documents` sweep |
| `app/cache.py` | Redis search cache; every error is treated as a miss |
| `app/services.py` | Parsing, chunking, RRF, snippet highlighting, cache keys (pure functions) |
| `app/core.py` | Settings, embedding adapter, SHA-256, SimHash, Hamming distance |
| `app/db.py` | ORM models, schema creation, the API engine and the per-task worker engine |

## Document lifecycle

`queued -> ready` or `queued -> failed`. A new version (`PUT /documents/{id}` or
`POST /documents/{id}/versions`) increments `version`, writes the new blob to a temporary file and
renames it into place, commits, deletes the old blob and queues indexing for the new version.
Reindex keeps the version. Delete removes the row (chunks cascade), then the blob, then the owner's
cached searches.

## Live progress

The worker reports `parsing`, `embedding` (with the chunk count), `ready` or `failed`; the API
reports `queued` and `deleted`. Each event is published on the owner's Redis channel
(`events:{owner_id}`) and `/events` relays it as Server-Sent Events, with a keepalive comment every
15 seconds. The stream starts with a `ready` frame; the UI refetches anything still `queued` at
that point, because events published before the subscription were missed. Events are best-effort
hints: the `documents` row stays the source of truth, `ready` is published only after the commit,
and the worker clears the owner's search cache just before announcing it so the search a client
runs next sees the new chunks. If the stream is unavailable the UI polls every 5 seconds while
documents are `queued`.

## Pagination

`GET /documents` pages on `(created_at, id)` descending with a keyset cursor, served by the
`ix_documents_owner_created` index. `updated_at` is not used because it changes while a document is
indexed, which would move rows between pages. A document created after the first page was read
appears at the top on a refresh and never repeats or hides older rows.

## Indexing transaction

```text
SELECT ... FROM documents WHERE id = :id FOR UPDATE
if version != expected_version: rollback, return "stale"
if status == 'ready': rollback, return "current"   -- duplicate of a finished job
parse blob -> chunks -> embeddings
DELETE FROM chunks WHERE document_id = :id
INSERT chunks (content, heading, embedding, ...)
UPDATE chunks SET search_vector = setweight(title,'A') || setweight(heading,'B') || setweight(content,'C')
UPDATE documents SET status = 'ready', metadata = ...
COMMIT
```

The row lock serialises two workers indexing the same document. On any error the transaction rolls
back (old chunks stay searchable) and the document is marked `failed` with the error, but only if
its version is unchanged. Celery retries the task up to 4 times with exponential backoff, and
acknowledges a message only after the task finishes (`acks_late`), so a worker crash redelivers it.

## Worker database access

Each Celery task calls `asyncio.run()`, which creates and then closes an event loop. An asyncpg
connection is tied to the loop that opened it, so a pooled engine shared between tasks would hand a
later task a connection from a closed loop. `worker_sessionmaker()` therefore creates an unpooled
engine per task and disposes it at the end.

## Search queries

Both paths share one scoping function: `chunks.owner_id = :owner`, `documents.owner_id = :owner`,
`documents.status = 'ready'`, plus the optional source-type and updated-time filters.

- **Keyword:** `search_vector @@ websearch_to_tsquery('english', :q)`, ordered by `ts_rank_cd`.
  `websearch_to_tsquery` accepts any input (quotes, `or`, `-term`) without syntax errors. All terms
  must appear in the same chunk.
- **Semantic:** `SET LOCAL hnsw.iterative_scan = strict_order`, then `ORDER BY embedding <=> :vector`.
  The ORDER BY has no tiebreaker column, because any extra sort key stops Postgres from using the
  HNSW index. A query with no word characters has a zero vector; it returns no semantic hits
  instead of NaN distances.
- **Hybrid:** each path returns a fixed 100 chunks (`HYBRID_CANDIDATES`, the maximum limit); RRF
  merges them by rank, so a shorter result list is always a prefix of a longer one.

## Cache

The key is `search:{owner}:{sha256(owner, query, mode, filters, limit)}`, with a 60-second TTL. The
worker and the delete endpoint remove `search:{owner}:*` after a change. Redis calls use 0.5-second
timeouts and any Redis error becomes a miss, so an outage slows search down but does not fail it.
