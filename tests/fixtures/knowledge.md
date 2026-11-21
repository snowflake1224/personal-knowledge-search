# Retrieval notes

Hybrid retrieval combines lexical precision with semantic recall. Reciprocal rank fusion is robust
because it combines rank positions without requiring scores from different systems to be calibrated.

## Operations

When an indexing job fails, inspect the Celery worker, correct the parser input, and requeue the
document. A complete rebuild is reserved for schema or embedding-model changes.
