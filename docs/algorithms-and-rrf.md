# Algorithms & Hybrid Retrieval Design

This note details the core ranking, deduplication, and chunking algorithms inside Kite (`sd4-knowledge-search`).

---

## 1. Deduplication Stack (Exact + Near-Duplicate)

1. **Exact byte deduplication (`sha256`):**
   - `UNIQUE(owner_id, sha256)` on `documents` guarantees an owner cannot upload identical bytes twice (returns `409 Conflict` with `{reason: "exact_duplicate", document_id}`), while preserving cross-tenant privacy (two different users can store identical files without learning about each other).
2. **Near-duplicate detection (64-bit Token SimHash in `app/core.py`):**
   - Tokenizes lowercase words with `\w+`, hashes each token with `blake2b(digest_size=8)`, maintains 64 signed bit weights (`+1` if bit `i` is `1`, `-1` if `0`), and folds into a signed 64-bit Postgres `BIGINT`.
   - At intake and after text extraction in the worker, Kite scans owner documents and computes `hamming(doc.simhash, candidate.simhash)`. Matches within `<= 3` bits are recorded in `documents.metadata.near_duplicates` as advisory candidates rather than silently dropped.

---

## 2. Heading-Aware Chunking (`app/services.py`)

- **Markdown section boundaries:** Splits input lines on Markdown headings (`^\s{0,3}#{1,6}\s+(.+)`) so each chunk carries the closest enclosing `heading` attribute (also indexed as a searchable field in Meilisearch).
- **Sliding word window:** Each section splits into `220`-word windows advancing by `step = target_words - overlap = 185` words (`35`-word tail-to-head overlap), keeping semantic continuity across chunk boundaries while remaining compact for `BAAI/bge-small-en-v1.5`.

---

## 3. Reciprocal Rank Fusion (`reciprocal_rank_fusion`)

- Raw Meilisearch ranking scores and pgvector cosine distances live on incompatible numerical scales. Tuning linear weighted combinations (`alpha * bm25 + (1 - alpha) * cos`) drifts across query distributions and document lengths.
- Instead, Kite retrieves top `3 * limit` hits from both Meilisearch (`keyword_hits`) and pgvector HNSW (`semantic_hits`) and merges only rank positions:
  $$\text{RRF}(d) = \sum_{L \in \{\text{lex}, \text{sem}\}} \frac{1}{60 + \text{rank}_L(d)}$$
- Consensus chunks ranking high in both lists leapfrog single-index outliers, ties break deterministically on `(-score, chunk_id)`, and snippets run `html.escape()` **before** inserting `<mark>` tags (`highlight()`).

---

## 4. Documented Engineering Caveats & Production Hardening

1. **Celery asyncpg engine lifecycle (`app/db.py` + `app/tasks.py`):** `db.py` creates a module-level `create_async_engine`, while Celery tasks invoke `asyncio.run(...)`. Under default prefork multi-tasking or `--pool=solo` reuse across multiple `asyncio.run` loops without `NullPool` or task-local engine disposal, reused pooled connections can conflict with a closed loop. Switching worker DB sessions to `NullPool` (or sync SQLAlchemy/psycopg in Celery tasks) eliminates cross-loop connection reuse.
2. **Grafana dashboard provisioning (`ops/grafana/`):** `ops/grafana/datasources/prometheus.yml` provisions Prometheus as Grafana's default datasource, while custom dashboard JSON definitions are not yet committed.
3. **Cloud Run Terraform starter (`infra/terraform/main.tf`):** `main.tf` provides the Cloud Run v2 API/Web services and runtime service account starter; Cloud SQL (`pgvector`), Memorystore (Redis), self-managed durable Meilisearch, GCS blob adapter, and Celery Worker/Beat Cloud Run Jobs are intentionally left as landing-zone additions documented in `infra/terraform/README.md`.
