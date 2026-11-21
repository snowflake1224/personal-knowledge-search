# High- and low-level design

![System Architecture](diagrams/architecture.svg)
![Ingestion & Hybrid RRF Pipeline](diagrams/ingestion-and-hybrid-rrf.svg)

See also: [Algorithms & RRF Deep-Dive](algorithms-and-rrf.md) · [Architecture Interview Guide](interview-guide.md)

## System context

The browser calls FastAPI with a short-lived bearer JWT. FastAPI is the sole authorization boundary
and applies `owner_id` to every user query. PostgreSQL is authoritative for users, documents,
versions, saved searches, alerts, chunks, and vectors. Blob bytes remain on a mounted local volume.
Redis is both Celery transport/result storage and short-lived query cache. Meilisearch is a
rebuildable lexical projection. Celery workers own CPU-heavy parsing and embedding; Beat schedules
alert evaluation.

Data flow:

1. API validates size and identity, computes exact SHA-256 and 64-bit token SimHash, and records near
   matches at Hamming distance at most three.
2. It stores the original bytes under an owner-scoped path and commits a queued document before
   publishing its id. Celery retries transient failures with exponential backoff.
3. The parser selects PDF extraction, HTML/bookmark extraction, or UTF-8 text. Chunking respects
   Markdown headings and uses 220 words with 35-word overlap.
4. FastEmbed runs `BAAI/bge-small-en-v1.5` on CPU to produce 384-dimensional normalized vectors.
   Existing chunks are replaced for the current version and lexical records are upserted.
5. Keyword retrieval uses Meilisearch. Semantic retrieval uses pgvector cosine distance. Hybrid
   retrieval combines ordered result ids with reciprocal-rank fusion (`k=60`). Results are bounded,
   highlighted, and cached under an owner/query/mode/filter digest.

## Data model and consistency

`documents` owns lifecycle (`queued`, `ready`, `failed`) and monotonic `version`. `(owner_id,
sha256)` enforces exact dedup. `chunks` cascade from documents, carry owner id for defense in depth,
and have an HNSW cosine index. Saved searches own periodic-alert configuration; alerts reference
both the search and matched document.

Postgres commits before jobs are published, so workers never observe an uncommitted document.
Postgres and Meilisearch cannot share a transaction; the latter is explicitly a projection.
Idempotent chunk replacement and Meilisearch upsert make retries safe. Rebuild restores projection
consistency. Production should add an outbox table if strict guaranteed task publication is needed.

## API contracts

`/auth/register` and `/auth/token` issue 12-hour HS256 tokens. `/documents/upload` accepts multipart
files up to 50 MiB; `/documents/note` accepts JSON; list/update/delete are owner-scoped. `/search`
accepts query, mode, repeated source filters, and bounded limit. `/saved-searches` and `/alerts`
support the discovery loop. `/admin/rebuild` requires the admin role. `/health` and `/metrics` are
operational endpoints.

## Scale and evolution

API and workers are stateless except local blob storage. For multiple hosts, replace the blob
adapter with GCS/S3 and publish after an outbox commit. Partition chunks by owner or time when table
size requires it. Increase workers based on queue latency; FastEmbed model memory determines safe
concurrency. Meilisearch should be self-managed on durable compute because Cloud Run filesystems are
ephemeral. An embedding-model migration requires a versioned vector column/index and controlled
rebuild; never mix dimensions or model score distributions.
