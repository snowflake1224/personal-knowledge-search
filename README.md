# SD-4 Personal Knowledge Search

A private, locally runnable search workspace for notes, Markdown, PDF, bookmark exports, text, and
source code. FastAPI owns identity and metadata; Celery parses and indexes asynchronously;
Meilisearch and pgvector provide lexical and semantic retrieval; Next.js provides the UI.

## Start locally

1. Copy `.env.example` to `.env` and replace `JWT_SECRET` and `MEILI_MASTER_KEY` (also update the
   Compose Meilisearch key if it changes).
2. Run `docker compose up --build`.
3. Open <http://localhost:43100>. API docs are at <http://localhost:48000/docs>, Prometheus at
   <http://localhost:49090>, and Grafana at <http://localhost:43001>.

The first indexing task downloads `BAAI/bge-small-en-v1.5` into the persistent model cache. No paid
API or GPU is used. For fast, offline tests set `DETERMINISTIC_EMBEDDINGS=true`; that path is a stable
hashing vector and must not be used for production relevance.

| Service | Host port |
| --- | ---: |
| Web | 43100 |
| API | 48000 |
| PostgreSQL | 45432 |
| Redis | 46379 |
| Meilisearch | 47700 |
| Prometheus | 49090 |
| Grafana | 43001 |

## Core workflows

- Register or sign in, then import a file or create a note.
- The API writes an immutable input blob, rejects owner-scoped SHA-256 duplicates, reports SimHash
  candidates, and queues Celery.
- The worker parses, heading-aware chunks with overlap, embeds on CPU, transactionally replaces
  pgvector chunks, and submits searchable records to Meilisearch.
- Search supports keyword, semantic, and RRF hybrid modes, source/update-time filters, highlighted
  snippets, owner isolation, and a 60-second Redis cache.
- Updating a note or posting a replacement file version increments its version and reindexes.
  Manual reindex preserves the version. Delete removes metadata, chunks, blob, and search records.
  Admin rebuild requeues every document. Saved searches are evaluated every five minutes and
  matching new documents create in-app alerts.

## Developer commands

```bash
python -m venv .venv
pip install -e ".[dev]"
DETERMINISTIC_EMBEDDINGS=true pytest -q
ruff check app tests
cd web && npm install && npm run build
docker compose config --quiet
```

See `docs/architecture.md`, `docs/low-level-design.md`, `docs/algorithms-and-rrf.md`,
`docs/engineering-faq.md`, `docs/security.md`, `docs/runbook.md`, and `infra/terraform/README.md`.

## Architecture Diagrams

![Kite System Architecture](docs/diagrams/architecture.svg)
![Ingestion Deduplication & Hybrid RRF Flow](docs/diagrams/ingestion-and-hybrid-rrf.svg)
