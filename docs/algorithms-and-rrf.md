# Retrieval algorithms

## Deduplication

- **Exact:** `UNIQUE (owner_id, sha256)` on `documents`. A second upload of the same bytes by the same
  owner returns `409 {"reason": "exact_duplicate", "document_id": ...}`. Two different users can
  store the same file without learning about each other.
- **Near-duplicate:** a 64-bit SimHash over lowercase word tokens (each token hashed with
  `blake2b`, 64 signed bit counters, sign of each counter becomes one bit). Documents of the same
  owner within Hamming distance 3 are recorded in `metadata.near_duplicates` as a report; they are
  not rejected. The API computes it on the raw bytes at upload, and the worker recomputes it on the
  extracted text.

## Chunking

Lines matching a Markdown heading start a new section, and each chunk keeps its section heading.
Each section is split into 220-word windows that advance 185 words, so neighbouring chunks share
35 words and a sentence on a boundary appears whole in at least one chunk.

## Keyword ranking

Each chunk's `search_vector` is

```sql
setweight(to_tsvector('english', title), 'A')
|| setweight(to_tsvector('english', coalesce(heading, '')), 'B')
|| setweight(to_tsvector('english', content), 'C')
```

so a match in the document title outranks one in a heading, which outranks one in the body. The
`english` configuration stems words (`assigning` and `assigned` both become `assign`) and drops stop
words. Queries go through `websearch_to_tsquery`, which never raises a syntax error on user input,
and are ranked with `ts_rank_cd` (cover density: matched terms close together score higher).

## Semantic ranking

`bge-small-en-v1.5` produces normalised 384-dimensional vectors. Chunks are ordered by cosine
distance through an HNSW index (`vector_cosine_ops`). HNSW is approximate: it explores a candidate
list of `ef_search` (default 40) entries. Because the owner filter is applied to those candidates,
the query turns on `hnsw.iterative_scan = strict_order`, which keeps scanning until enough rows
pass the filter or the scan limit is reached.

## Reciprocal Rank Fusion

Full-text ranks and cosine similarities are on different scales, so adding them would need weights
tuned per query type. RRF uses only positions:

$$\text{RRF}(d) = \sum_{L \in \{\text{keyword},\ \text{semantic}\}} \frac{1}{60 + \text{rank}_L(d)}$$

A chunk near the top of both lists beats one that is first in only one. Ties are broken by chunk id
so the order is deterministic. Each list contributes a fixed 100 candidates (the API's maximum
limit). An earlier version fetched 3 x limit, which made the fused order depend on the requested
limit: a chunk ranked 10th by keywords counted for `limit=10` but not for `limit=3`.

## What the evaluation showed

From [eval/results.md](../eval/results.md) (30 documents, 40 queries, real model):

- Keyword mode found every rare identifier but none of the 16 paraphrased queries, because all
  terms must appear in one chunk.
- Semantic mode found every paraphrase but missed `Retry-After`, a rare header name.
- Hybrid found the relevant document in the top 5 for all 40 queries (MRR@10 0.90).
- An "any term" keyword leg for hybrid (OR of the query terms) was tested and scored lower on
  paraphrases (Recall@5 0.94 against 1.00) because common words pulled in unrelated chunks, so the
  stricter leg is the default.

## Snippets

`highlight()` cuts a bounded window around the first matching term, HTML-escapes it, and only then
inserts `<mark>` tags, so imported content cannot inject markup into the UI. Words on Postgres's
english stop list ("the", "how", "and") are not marked, because full-text search ignores them.
