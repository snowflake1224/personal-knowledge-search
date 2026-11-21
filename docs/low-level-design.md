# Low-level design

## Modules and boundaries

`app/main.py` is the HTTP boundary. It validates typed request data, resolves JWT identity, applies
owner predicates, persists metadata, and publishes document IDs rather than document contents.
`app/tasks.py` is the asynchronous consistency boundary. Its idempotent indexing task reads the
authoritative blob and current document version, replaces PostgreSQL chunks, then replaces the
Meilisearch projection. `app/services.py` contains deterministic parsing, chunking, highlighting,
cache-key, and ranking functions. `app/core.py` owns configuration, hashing, SimHash, and the
FastEmbed adapter. `app/db.py` is the ORM model and connection factory.

## Lifecycle and failure semantics

A document moves `queued -> ready` or `queued -> failed`. Upload commits the row and local blob before
publishing the Celery message. A retry deletes and recreates chunks, then submits a Meilisearch
delete-by-filter followed by add operations; Meilisearch serializes tasks for an index. Updating a
note increments `version`, replaces the blob, and queues the same idempotent path. Manual reindex
keeps the version and rebuilds derived data. Delete first removes the owner-scoped authoritative row
and blob, then asynchronously deletes lexical records. The lexical projection can always be rebuilt.

PostgreSQL and Meilisearch do not share a transaction. A worker crash can therefore leave a stale
lexical projection until retry or rebuild, but it cannot expose another owner's records because
every lexical query includes `owner_id`. Redis cache entries expire after 60 seconds and are
invalidated for the owner when indexing finishes or deletion reaches the projection. Cache outages
do not fail durable indexing.

## Parsing, chunking, and deduplication

Raw SHA-256 is unique per owner and protects exact byte identity. A signed 64-bit token SimHash is
computed at intake and recomputed over extracted text by the worker. Documents within Hamming
distance three are reported as candidates, not automatically discarded. PDF pages are extracted
with pypdf. Netscape HTML and Chrome/Firefox-style JSON bookmark trees are flattened to title/URL
text. Other Markdown, text, and source files use replacement-safe UTF-8 decoding.

Markdown headings delimit sections. Each section is divided into 220-word windows with 35-word
overlap. Empty documents fail validation or produce no chunks. FastEmbed
`BAAI/bge-small-en-v1.5` emits 384-dimensional CPU vectors. Tests explicitly substitute stable
hashing vectors; production defaults never use that fallback.

## Retrieval contract

Keyword search asks Meilisearch for three times the requested limit. Semantic search asks pgvector
for the same candidate count ordered by cosine distance. Both support owner, source type, and
updated-time bounds. Hybrid mode performs reciprocal-rank fusion with `k=60`, deterministic ID
tie-breaking, then truncates. The API escapes source text before adding `<mark>` elements and returns
bounded snippets. The cache key includes owner, normalized filters, query, and mode.

## Scheduled alerts and operations

Celery Beat evaluates enabled saved searches every five minutes. It only considers ready documents
updated after the search watermark, honors saved source filters, and creates in-app alert rows for
lexical matches. Operators use document reindex for isolated repair and admin rebuild after schema,
model, or projection loss. Prometheus records request count and latency; Grafana is provisioned with
Prometheus. The runbook defines backup, restore, queue, parser, database, and secret incidents.
