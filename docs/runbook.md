# Operations runbook

## Service objectives and signals

Target 99.9% API availability, p95 cached search below 250 ms, p95 uncached hybrid search below
1.5 seconds, and 99% of imports ready within five minutes. Alert on API 5xx rate, search latency,
Celery queue age, failed document count, Postgres connections/disk, Redis memory/evictions,
Meilisearch health/disk, and worker restarts. Prometheus scrapes API and Meilisearch; provisioned
Grafana uses it as the default data source.

## Routine operation

- Start: `docker compose up -d --build`; inspect `docker compose ps`.
- Stop without data loss: `docker compose down`. Never add `-v` unless intentionally destroying all
  local data.
- Logs: `docker compose logs --since=15m api worker beat meilisearch`.
- Backup: stop writes or take consistent Postgres `pg_dump`, copy the blob volume, and snapshot
  Meilisearch. Record the embedding model and app version. Test restore quarterly.
- Upgrade: back up, review migration, deploy database-compatible code, run migration, roll workers,
  then web/API. Rebuild only when index schema or embedding model changes.

## Incidents

Failed imports: inspect `documents.error` and worker logs. Validate source file locally, correct the
parser/resource limit, set status to queued, and re-run `index_document`. Repeated failures should
enter a dead-letter workflow rather than retry forever.

Search misses: confirm document is ready, chunks exist, Meilisearch contains its ids, and owner/source
filters match. Compare keyword and semantic modes. If Postgres is correct but lexical data is stale,
run admin rebuild. Preserve evidence before rebuild when diagnosing data loss.

Queue backlog: check Redis availability and queue depth, then worker memory/CPU. Scale worker
replicas gradually; each process loads the embedding model. Avoid high concurrency that swaps.

Postgres saturation: identify long queries and pool exhaustion. Reduce API concurrency, stop rebuilds,
and confirm the HNSW/owner indexes. Do not kill migrations blindly.

Meilisearch unavailable: semantic mode remains conceptually available but hybrid currently returns an
error; restore Meilisearch, then rebuild the lexical projection. A future enhancement should degrade
hybrid to semantic with an explicit warning.

Compromised secret: revoke ingress, rotate JWT and service credentials, restart every consumer,
invalidate sessions, inspect audit/network logs, and notify affected users per policy.

## Recovery verification

Restore into an isolated environment, compare document/chunk counts and hashes, perform known golden
queries, verify owner isolation, open random blobs, and run fixture E2E. A Postgres-only restore is
not complete without blobs; Meilisearch may be rebuilt from Postgres and blobs.
