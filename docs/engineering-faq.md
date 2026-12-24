# Engineering FAQ

## Short summary

A multi-user document search service. FastAPI stores documents in Postgres and queues indexing
jobs on Celery. The worker parses each document, splits it into heading-aware chunks, embeds them
locally on the CPU, and writes chunk text, a weighted full-text vector and an embedding into one
Postgres table in a single transaction. Search runs Postgres full-text search, pgvector HNSW
search, or both merged with Reciprocal Rank Fusion. A 40-query evaluation measures each mode.

## Why keep keyword and vector search in Postgres instead of a search engine plus a vector store?

With two stores, every document change is a dual write with no shared transaction, so one index
can lag behind or keep deleted documents. With both in Postgres the chunk row carries its text,
`tsvector` and embedding, and one commit updates all three. The cost is weaker lexical features
than a dedicated engine (no typo tolerance, no BM25), which is acceptable for a personal corpus.
An earlier version used Meilisearch and needed rebuild tooling to repair drift; moving to Postgres
removed that class of bug.

## How do retries and out-of-order jobs avoid corrupting a document?

Each job carries the version it was queued for. The worker takes a row lock with
`SELECT ... FOR UPDATE` and returns `stale` if the version changed. Chunk replacement (delete old,
insert new) happens in the same transaction, so a retry repeats the same work and a failure leaves
the previous chunks in place.

## Why RRF instead of a weighted sum of scores?

`ts_rank_cd` values and cosine similarities have unrelated ranges that move with query length and
corpus. A weighted sum needs labelled data to tune and drifts. RRF only uses ranks, needs no
tuning beyond `k = 60`, and rewards results both methods agree on.

## What was the subtle bug with filtered vector search?

An HNSW scan returns about `ef_search` (40) nearest candidates, and the `owner_id` filter runs
afterwards. If another user owns the 40 nearest chunks, the filter removes all of them and the query
returns nothing. pgvector 0.8's iterative scan continues past the first batch. The test suite has a
case with 60 close chunks for one user and 1 distant chunk for another. It forces the HNSW plan and
fails if the iterative scan is turned off.

A second issue appeared while writing that test: ordering by `distance, id` stops Postgres from
using the HNSW index at all, because the index can only produce the distance order. The tiebreaker
was removed.

## Why does each Celery task create its own database engine?

Celery tasks are synchronous, so each one runs the async code with `asyncio.run()`, which opens and
closes an event loop. asyncpg connections are bound to their loop, so a pool shared across tasks
would hand out connections from closed loops. A per-task unpooled engine avoids that at the cost of
one connection setup per task, which is small next to parsing and embedding.

## How is stored XSS prevented?

Bookmark HTML is reduced to title and URL text by BeautifulSoup during parsing. Snippets are
HTML-escaped before `<mark>` tags are added. PDFs must start with `%PDF-`, and are limited to 2,000
pages and 20 MB of extracted text.

## What would you change for production?

- Object storage for blobs.
- A transactional outbox for job publishing.
- An external identity provider instead of local registration with symmetric JWT signing.
- A sliding-window or token-bucket rate limiter instead of fixed windows, which allow a burst of up
  to twice the limit across a window boundary.
- Sandboxed parsing with CPU and memory limits.
- Recall monitoring for HNSW (`ef_search` tuning) as the table grows.
