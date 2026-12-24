# Security design

## Threat model

Assets are private document bytes, extracted text, embeddings, credentials and search history.
Likely threats are cross-user access, credential stuffing, hostile files, query injection, path
traversal, and leaked local defaults.

## Controls

- **Ownership.** Every read and write takes the owner id from the verified JWT. Search applies the
  owner filter to both chunks and documents. Other users' documents return `404`, not `403`, so
  their existence is not revealed. Tests cover this for every search mode.
- **Passwords.** Hashed with bcrypt. Registration requires at least ten characters; passwords over
  72 bytes are rejected instead of silently truncated.
- **Sessions.** Access tokens are HS256 JWTs that live 15 minutes and carry `type: access`; the API
  rejects any other token type. The refresh token is an opaque random string, stored only as its
  SHA-256, and sent as an `httpOnly`, `SameSite=Strict` cookie scoped to `/auth`, so page scripts
  cannot read it and other routes never receive it. Each refresh revokes the token and issues a new
  one in the same family. Presenting an already-rotated token means a copy exists, so the whole
  family is revoked. `SameSite=Strict` is also the CSRF defence for `/auth/refresh` and
  `/auth/logout`. The access token lives only in browser memory.
- **Rate limits.** Per user and minute: 120 searches and 120 writes (uploads, notes, versions,
  reindex). Login is limited to 10 attempts per minute per address and account. Limits are fixed
  windows in Redis and answer `429` with `Retry-After`. If Redis is down they let requests through,
  like the cache.
- **Request ids.** Every response carries `X-Request-ID`. A client-supplied id is reused only if it
  is 1 to 64 characters of `A-Za-z0-9._-`; anything else is replaced, so ids cannot inject header or
  log content. Request logs are one JSON line with the id, route template, status and duration,
  and never contain query text or tokens.
- **Live updates.** `/events` is authenticated and subscribes only to the caller's own channel.
  The browser reads it with `fetch`, so the token travels in a header, not in a URL.
- **Queries.** SQL values are bound parameters. Full-text input goes through
  `websearch_to_tsquery`, which accepts arbitrary text without syntax errors. Tests send quotes,
  operators, SQL fragments and script tags in every mode.
- **Files.** Uploads are limited to 50 MiB. Blob paths are server-generated UUIDs, never the
  uploaded name. PDFs need a valid signature and are limited to 2,000 pages and 20 MB of extracted
  text. Bookmark JSON nesting is limited to 100 levels. Parsing runs in the worker, not the API.
- **Output.** Snippets are HTML-escaped before `<mark>` tags are inserted.
- **Containers.** API and worker run as a non-root user (uid 65532).
- **Secrets.** `.env` is git-ignored; example values are marked local-only.

## Privacy and retention

Deleting a document removes its row, and its chunks and embeddings cascade in the same
transaction. The blob is deleted after the commit, and the owner's cached searches are cleared.
Embeddings can leak meaning and need the same protection as the text. Logs should not contain
query text, document content, tokens or passwords.

## Known gaps before internet exposure

- Symmetric HS256 access tokens cannot be revoked before their 15 minutes are up (refresh tokens
  can). Use an identity provider or asymmetric keys.
- Two browser tabs refreshing with the same token at the same moment look like token replay and end
  the session. A short reuse grace window would avoid that.
- Open self-registration with no email verification or MFA, and no per-address limit on registration.
- The cookie defaults suit one site (UI and API on `localhost`). A cross-site deployment needs
  `REFRESH_COOKIE_SAMESITE=none` and `REFRESH_COOKIE_SECURE=true`, which weakens the CSRF defence.
- `/metrics` is unauthenticated and should stay on a private network.
- Parsers are not sandboxed and there is no malware scanning.
- Local default database password in `docker-compose.yml`.
