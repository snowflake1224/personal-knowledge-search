# Architecture

Diagrams: [system](diagrams/architecture.mmd), [ingestion and hybrid search](diagrams/ingestion-and-hybrid-rrf.mmd).
See also: [low-level design](low-level-design.md), [retrieval algorithms](algorithms-and-rrf.md).

## Components

| Component | Responsibility |
|---|---|
| Next.js UI | Sign-in, import with upload progress, paginated document list, search, document details, live indexing status, admin rebuild |
| FastAPI | Authentication and sessions, rate limits, ownership checks, ingestion, search, live-progress stream, metrics |
| PostgreSQL 16 + pgvector 0.8 | Source of truth for users, documents and chunks; full-text and vector indexes |
| Celery worker | Parsing, chunking, embedding, chunk replacement |
| Redis 7 | Celery broker, a 60-second search-result cache, rate-limit counters, and pub/sub for live indexing progress |
| Blob volume | Original uploaded bytes |

The API is the only authorisation boundary. Every query takes the owner id from the verified JWT,
never from request parameters.

## Data flow

1. **Ingest.** The API checks size and identity, computes SHA-256 (exact duplicate check per owner)
   and a 64-bit SimHash (near-duplicate report, Hamming distance at most 3), writes the bytes to the
   blob volume and commits a `queued` document row. Only then does it publish
   `index_document(id, version)`.
2. **Index.** The worker locks the document row, skips the job if the version moved on, parses the
   blob, splits it into heading-aware chunks (220 words, 35 overlap) and embeds each chunk with
   `bge-small-en-v1.5` (384 dimensions, CPU). In one transaction it deletes the old chunks, inserts
   the new ones with their vectors, fills each chunk's weighted `tsvector` (title A, heading B,
   body C), and marks the document `ready`. It then clears the owner's cached searches.
3. **Search.** Keyword mode runs `websearch_to_tsquery` against the GIN index, ranked by
   `ts_rank_cd`. Semantic mode orders by cosine distance using the HNSW index. Hybrid mode takes a
   fixed 100 candidates from each and merges them with Reciprocal Rank Fusion (k = 60). Results
   are cached per owner, query, mode, filters and limit for 60 seconds.

## Data model

- `users`: email (unique), bcrypt hash, role.
- `documents`: owner, title, source type, blob path, SHA-256 (unique per owner), SimHash, status
  (`queued`, `ready`, `failed`), version, metadata (parser output, near-duplicates), error.
- `chunks`: document, owner (kept on the chunk so search can filter without a join first),
  version, position, heading, content, `vector(384)` with an HNSW cosine index, `tsvector` with a
  GIN index. Chunks cascade on document delete.

## Consistency

Keyword and vector data share a row and a transaction, so they cannot disagree. The remaining
gap is between the database commit and the broker publish: if the API dies after committing and
before publishing, the document stays `queued`. A sweep in the worker (Celery beat, every minute)
republishes documents still `queued` 5 minutes after their last change, and records `requeued_at`
in the document's metadata so each one is republished at most once per 5 minutes. A duplicate job
for a version that is already `ready` is skipped. A transactional outbox (an `index_jobs` table
written in the same transaction and relayed to the broker) would close the gap without the delay;
it is not implemented.

## Scaling

- API and workers are stateless apart from the blob volume. Multiple hosts need object storage.
- Worker concurrency is bounded by memory, because each process loads the embedding model.
- One Postgres instance holds everything. At larger scale, partition `chunks` by owner, add read
  replicas for search, and tune HNSW `ef_search` against measured recall.
- Changing the embedding model needs a new vector column and a full rebuild; vectors from
  different models must not be compared.
