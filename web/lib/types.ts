export type SourceType = "file" | "markdown" | "pdf" | "bookmark" | "text" | "code" | "note";
export type Status = "queued" | "ready" | "failed";
export type Stage = "queued" | "parsing" | "embedding" | "ready" | "failed" | "deleted";
export type Mode = "hybrid" | "keyword" | "semantic";

export const SOURCE_TYPES: SourceType[] = ["note", "markdown", "pdf", "bookmark", "text", "code", "file"];
export const MODES: Mode[] = ["hybrid", "keyword", "semantic"];

export type NearDuplicate = { id: string; title: string; distance: number };

export type DocumentRecord = {
  id: string;
  title: string;
  source_type: SourceType;
  source_uri: string | null;
  status: Status;
  version: number;
  metadata: { near_duplicates?: NearDuplicate[]; parser?: unknown; [key: string]: unknown };
  error: string | null;
  created_at: string;
  updated_at: string;
  chunk_count?: number;
};

export type DocumentPage = { items: DocumentRecord[]; next_cursor: string | null };

export type LibraryStats = {
  total: number;
  by_status: Partial<Record<Status, number>>;
  by_source: Partial<Record<SourceType, number>>;
};

export type Hit = {
  chunk_id: string;
  document_id: string;
  title: string;
  source_type: SourceType;
  heading: string | null;
  snippet: string;
  score: number;
};

export type SearchResponse = { query: string; mode: Mode; hits: Hit[]; cached: boolean };

export type SearchParams = {
  q: string;
  mode: Mode;
  sourceTypes: SourceType[];
  updatedAfter?: string;
  limit?: number;
};

export type DocumentEvent = {
  type: "document";
  document_id: string;
  version: number;
  stage: Stage;
  chunks?: number;
  error?: string;
};

export type LiveState = "connecting" | "live" | "offline";
