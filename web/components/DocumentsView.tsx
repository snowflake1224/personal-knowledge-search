"use client";
import { useEffect, useState } from "react";
import { useDebounced } from "../lib/hooks";
import type { Status } from "../lib/types";
import type { Library } from "../lib/useLibrary";
import { StatusBadge } from "./StatusBadge";

export function formatDate(value: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function DocumentsView({ library, onOpen }: { library: Library; onOpen: (id: string) => void }) {
  const { items, filters, setFilters, stats, progress, loading, error, nextCursor, loadMore } = library;
  const [title, setTitle] = useState(filters.q);
  const debouncedTitle = useDebounced(title.trim(), 300);

  useEffect(() => {
    setFilters((current) => current.q === debouncedTitle ? current : { ...current, q: debouncedTitle });
  }, [debouncedTitle, setFilters]);

  const filtered = Boolean(filters.q || filters.status);
  return (
    <>
      <div className="toolbar">
        <h1>Documents</h1>
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Filter by title"
          aria-label="Filter by title" />
        <select value={filters.status} aria-label="Status"
          onChange={(e) => setFilters((current) => ({ ...current, status: e.target.value as Status | "" }))}>
          <option value="">All statuses</option>
          <option value="queued">Indexing</option>
          <option value="ready">Ready</option>
          <option value="failed">Failed</option>
        </select>
      </div>
      <p className="meta">
        {filtered || !stats
          ? `${items.length}${nextCursor ? "+" : ""} matching documents`
          : `Showing ${items.length} of ${stats.total} documents`}
      </p>
      {error && <div className="notice error" role="alert">{error}</div>}
      <div className="table" aria-busy={loading}>
        <div className="row head">
          <span>Title</span><span>Source</span><span>Version</span><span>Status</span><span>Added</span>
        </div>
        {items.map((doc) => (
          <button type="button" key={doc.id} className="row" onClick={() => onOpen(doc.id)}>
            <strong>{doc.title}</strong>
            <span>{doc.source_type}</span>
            <span>v{doc.version}</span>
            <StatusBadge status={doc.status} progress={progress[doc.id]} />
            <span className="date">{formatDate(doc.created_at)}</span>
          </button>
        ))}
      </div>
      {!loading && items.length === 0 && (
        <div className="empty">
          <h2>{filtered ? "Nothing matches these filters" : "No documents yet"}</h2>
          <p>{filtered ? "Clear the filters to see everything." : "Import files or write a note to get started."}</p>
        </div>
      )}
      {nextCursor && (
        <button type="button" className="ghost more" disabled={loading} onClick={() => void loadMore()}>
          {loading ? "Loading…" : "Load more"}
        </button>
      )}
    </>
  );
}
