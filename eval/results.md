# Retrieval evaluation

Corpus: 30 documents (`eval/corpus.json`), several of them deliberate look-alikes of others. Queries: 40 (`eval/queries.json`): 15 reuse the document's own terms, 16 are paraphrases that avoid them, and 9 are rare identifiers such as config names. Embeddings: `BAAI/bge-small-en-v1.5`.

Metrics are document-level. Recall@5 is the share of relevant documents in the top 5. MRR@10 is the mean of 1/rank of the first relevant document (0 if not in the top 10).

| Variant | all (40): Recall@5 | all: MRR@10 | exact (15): Recall@5 | exact: MRR@10 | paraphrase (16): Recall@5 | paraphrase: MRR@10 | identifier (9): Recall@5 | identifier: MRR@10 |
|---|---|---|---|---|---|---|---|---|
| keyword (all terms, the `keyword` mode) | 0.57 | 0.57 | 0.93 | 0.93 | 0.00 | 0.00 | 1.00 | 1.00 |
| keyword (any term) | 0.95 | 0.82 | 1.00 | 1.00 | 0.88 | 0.62 | 1.00 | 0.87 |
| semantic | 0.97 | 0.87 | 1.00 | 1.00 | 1.00 | 0.76 | 0.89 | 0.85 |
| hybrid, all-terms keyword leg (the `hybrid` mode) | 1.00 | 0.90 | 1.00 | 1.00 | 1.00 | 0.76 | 1.00 | 1.00 |
| hybrid, any-term keyword leg | 0.97 | 0.89 | 1.00 | 1.00 | 0.94 | 0.76 | 1.00 | 0.93 |

## Queries whose relevant document was not in the top 5

- **keyword (all terms, the `keyword` mode)** (17): "Idempotency-Key header 409", "why does my table keep growing after I delete rows", "how does the database keep committed data after a power cut", "make lookups that filter on two columns fast", "find similar embeddings quickly without comparing against all of them", "keep all events for one customer in order", "send a message only if the database change was saved", "customer submits the same payment twice by accident", "stop one user from flooding the API with requests", "stop calling a downstream service that keeps failing", "every client retries at the same moment and overloads the server", "a popular entry expires and thousands of requests hit the database at once", "add a server without moving most of the keys", "check whether an item was seen before using very little memory", "a stolen login token keeps working after the user signs out", "container keeps getting restarted because it boots slowly", "rebuilding the image reinstalls every package after a small code change"
- **keyword (any term)** (2): "find similar embeddings quickly without comparing against all of them", "customer submits the same payment twice by accident"
- **semantic** (1): "Retry-After"
- **hybrid, all-terms keyword leg (the `hybrid` mode)** (0): none
- **hybrid, any-term keyword leg** (1): "find similar embeddings quickly without comparing against all of them"

## Caveats

- The corpus and queries were written by the project author, and each query has one relevant document, so this measures whether the pipeline works as designed, not quality on real notes.
- With 40 queries, one query moves overall Recall@5 by 0.025; small differences between variants are not significant.
- All-terms keyword matching is per chunk: a query whose terms fall in different chunks of the same document does not match (see the `Idempotency-Key header 409` miss).
