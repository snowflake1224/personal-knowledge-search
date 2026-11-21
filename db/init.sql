CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
  id uuid PRIMARY KEY, email varchar(320) UNIQUE NOT NULL, password_hash varchar(255) NOT NULL,
  role varchar(32) NOT NULL DEFAULT 'user', created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS documents (
  id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title varchar(500) NOT NULL, source_type varchar(32) NOT NULL, source_uri text, blob_path text,
  sha256 varchar(64) NOT NULL, simhash bigint NOT NULL, status varchar(32) NOT NULL DEFAULT 'queued',
  version integer NOT NULL DEFAULT 1, metadata jsonb NOT NULL DEFAULT '{}', error text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_document_owner_sha UNIQUE(owner_id, sha256)
);
CREATE INDEX IF NOT EXISTS ix_documents_owner ON documents(owner_id);
CREATE INDEX IF NOT EXISTS ix_documents_status ON documents(status);
CREATE TABLE IF NOT EXISTS chunks (
  id uuid PRIMARY KEY, document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE, version integer NOT NULL,
  position integer NOT NULL, heading varchar(500), content text NOT NULL, token_count integer NOT NULL,
  embedding vector(384) NOT NULL, metadata jsonb NOT NULL DEFAULT '{}',
  UNIQUE(document_id, version, position)
);
CREATE INDEX IF NOT EXISTS ix_chunks_owner ON chunks(owner_id);
CREATE INDEX IF NOT EXISTS ix_chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE TABLE IF NOT EXISTS saved_searches (
  id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name varchar(200) NOT NULL, query text NOT NULL, filters jsonb NOT NULL DEFAULT '{}',
  alerts_enabled boolean NOT NULL DEFAULT false, last_alerted_at timestamptz
);
CREATE TABLE IF NOT EXISTS alerts (
  id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  saved_search_id uuid NOT NULL REFERENCES saved_searches(id) ON DELETE CASCADE,
  document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  message text NOT NULL, read_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_alert_search_document UNIQUE(saved_search_id, document_id)
);
