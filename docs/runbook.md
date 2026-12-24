# Operations runbook

## Signals

- `/metrics` exposes `sd4_http_requests_total` (by method, route, status) and
  `sd4_http_request_duration_seconds`.
- Each request logs one JSON line (`request_id`, route, status, `duration_ms`). A user can quote the
  `X-Request-ID` of a failed response and `docker compose logs api | grep <id>` finds it. Rate-limited
  requests show as status 429.
- Watch API 5xx rate and search latency, documents stuck in `queued`, the count of `failed`
  documents, Celery queue length in Redis, Postgres connections and disk, and worker restarts.

## Routine operation

- Start: `docker compose up -d --build`, then `docker compose ps`.
- Stop without losing data: `docker compose down`. Adding `-v` deletes all volumes.
- Logs: `docker compose logs --since=15m api worker`.
- Backup: `pg_dump` the database and copy the blob volume at the same point in time. Record the
  embedding model name with the backup.
- Upgrade: back up, run `alembic upgrade head` (the API container does this on start), restart
  workers, then the API and web.

## Incidents

**Import stuck in `queued`.** The job was lost between commit and publish, or the worker is down.
The worker's sweep republishes it after 5 minutes (log line `requeue_stuck_documents`). If it is
still `queued`, check `docker compose ps worker` and the logs, then `POST /documents/{id}/reindex`.

**Import `failed`.** Read `documents.error` and the worker log. Fix the file or the parser limit,
then reindex. Celery already retried the task up to 4 times.

**Search misses a document.** Confirm the document is `ready` and has chunks
(`GET /documents/{id}` shows `chunk_count`). Compare keyword and semantic modes: keyword needs every
term in one chunk, semantic needs related meaning. Check the source-type and date filters.

**Redis down.** Search keeps working with no cache (0.5-second timeout per call), and new imports
cannot be queued until Redis is back. Documents left in `queued` are republished by the sweep
once Redis and the worker are back.

**Postgres slow.** Look for long queries and pool exhaustion. Confirm the plan for semantic queries
still uses `ix_chunks_embedding` (`EXPLAIN`). Pause admin rebuilds.

**Embedding model change.** Requires a new vector column and index, then `POST /admin/rebuild`.
Do not mix vectors from two models.

**Leaked secret.** Rotate `JWT_SECRET` (this logs out every user) and database credentials,
restart all services, and review access logs.

## Restore check

Restore into an isolated environment. Compare document and chunk counts. Run
`scripts/evaluate.py` against a scratch database and the test suite. Open a sample of blobs.
A database restore without the matching blobs is incomplete.
