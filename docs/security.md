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

- Symmetric HS256 JWTs with a 12-hour lifetime and no revocation. Use an identity provider or
  asymmetric keys with short-lived tokens.
- Open self-registration with no email verification, MFA or login rate limit.
- `/metrics` is unauthenticated and should stay on a private network.
- Parsers are not sandboxed and there is no malware scanning.
- Local default database password in `docker-compose.yml`.
