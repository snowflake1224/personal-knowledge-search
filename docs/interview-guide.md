# Architecture Deep-Dive & Interview Guide

Use this guide when walking through Kite's dual-index architecture, ingestion safety, and RRF search trade-offs.

---

## 1. 60-Second Elevator Pitch

> Kite is a private multi-user personal knowledge search platform built with FastAPI, Next.js, Celery, PostgreSQL/pgvector, Meilisearch, and Redis. Every note, PDF, source file, and bookmark export is deduplicated per owner (SHA-256 + 64-bit SimHash), queued after Postgres commits, parsed asynchronously into heading-aware 220-word chunks with 35-word overlap, embedded locally on CPU with `BAAI/bge-small-en-v1.5`, and projected into both a pgvector HNSW index and a rebuildable Meilisearch index merged via Reciprocal Rank Fusion (`k=60`).

---

## 2. Core Technical Interview Q&A

### Q1: Why store authoritative chunks + vectors in PostgreSQL/pgvector alongside Meilisearch instead of using a vector DB only?
- Postgres holds authoritative relational ownership (`users`, `documents`, `chunks`, `saved_searches`, `alerts`), HNSW vector cosine search, and transactional version control in a single durable ACID engine.
- Meilisearch excels at typo-tolerant prefix/lexical matching and highlighted full-text search, and is treated strictly as a **rebuildable projection** (`POST /admin/rebuild`). A worker crash can leave Meilisearch momentarily behind, never leaking cross-tenant rows because every query enforces `owner_id = "<jwt_sub>"`.

### Q2: How do out-of-order updates or retries avoid corrupting a document's version in Celery?
- `index_document(document_id, expected_version)` locks the document row via `SELECT ... FOR UPDATE`, returns immediately if `doc.version != expected_version`, replaces Postgres chunks cleanly within the transaction, and then submits `delete_documents(filter='document_id = ...')` followed by `add_documents(...)` to Meilisearch (which processes per-index tasks sequentially).

### Q3: Why RRF (`k=60`) instead of normalizing BM25 + cosine scores?
- Cosine similarity clusters narrowly (e.g. `0.72–0.88`) while lexical relevance scores vary wildly across query token counts and corpus sizes. RRF depends purely on ordinal ranks, requires zero labeled training data to tune weights, and rewards consensus chunks cleanly.

### Q4: How do you prevent stored XSS from malicious Markdown/HTML imports or file names?
- Bookmarks and HTML exports are stripped to plain anchor text/URL pairs using BeautifulSoup during parsing, PDFs enforce `%PDF-` header signature + page (`2,000`) and extracted-text (`20 MB`) bounds, and `highlight()` calls `html.escape()` on the raw chunk window **before** wrapping query terms in `<mark>`.

### Q5: What breaks first when moving this Docker Compose topology to Google Cloud Run (`infra/terraform/main.tf`)?
- First, local blob files (`/tmp/blobs` on Cloud Run) are ephemeral — `app/main.py` and `app/tasks.py` must swap to a GCS/S3 blob store. Second, Meilisearch requires persistent SSD disk so it cannot run on stateless Cloud Run (host on durable GCE/GKE inside VPC). Third, `app/db.py` should switch worker engines to `NullPool` or synchronous `psycopg` so repeated `asyncio.run()` calls in Celery tasks never share an `AsyncEngine` pool across event loops.
