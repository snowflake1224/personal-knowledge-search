# Security design

## Threat model and controls

Assets are private document bytes, extracted text, embeddings, credentials, and search history.
Likely threats include cross-user data access, credential stuffing, hostile parser input, path
traversal, search-filter injection, dependency compromise, and leaked local defaults.

- Every read and mutation derives owner identity from a signed JWT, never request parameters.
- Passwords use adaptive bcrypt hashing. Registration requires ten characters; deployments should
  add breached-password checks, email verification, MFA, and per-IP/account throttling.
- Blob names use server-generated UUIDs and sanitize uploaded names with `Path(...).name`.
- Upload size is bounded. Parser execution belongs in workers; production should additionally use
  content sniffing, malware scanning, PDF parser sandboxing, decompression limits, and worker
  CPU/memory/time limits.
- SQLAlchemy binds SQL values. Meilisearch filters are generated from authenticated ids and a
  constrained source list; source values should be enum-validated before exposing arbitrary source
  creation.
- HTML snippets only contain server-inserted `<mark>` around extracted plain text. Bookmark HTML is
  converted to text. If rich HTML import is added, sanitize it before returning to the UI.
- `.env` and local blobs are ignored. Example credentials are explicitly local. Production secrets
  belong in Secret Manager and should be rotated; never put secret values in Terraform state.
- Containers run as non-root where supported. Pin images by digest and dependencies with lock files
  before release; run vulnerability and license scans in the release pipeline.
- Encrypt managed disks, backups, Redis, Postgres, and Meilisearch transport. Put services on private
  networks; only web/API ingress should be public. Enable audit logs for login, export, delete,
  admin rebuild, and privilege changes.

## Retention and privacy

Delete removes the authoritative row, cascading chunks and alerts, schedules lexical deletion, and
removes the local blob. Backups and Meilisearch snapshots require a documented retention window and
eventual purge. Embeddings can leak semantic information and must receive the same protection as
source text. Logs must not contain query text, extracted content, bearer tokens, passwords, or full
exception payloads from hostile files.

## Known deployment gaps

The local project uses symmetric JWT signing, permissive self-registration, and local default
service passwords. Before internet exposure use an external OIDC provider or rotated asymmetric
keys, CSRF-safe secure cookies if browser-only, rate limiting, account lifecycle controls, a cloud
blob adapter, and a network policy. Prometheus and Grafana local ports are unauthenticated/defaulted
and must not be publicly reachable.
