"use client";
import { type FormEvent, useEffect, useState } from "react";
import * as api from "../lib/api";
import { errorMessage, useDebounced } from "../lib/hooks";
import { MODES, type Mode, SOURCE_TYPES, type SearchResponse, type SourceType } from "../lib/types";

const WINDOWS = [
  { label: "Any time", days: 0 },
  { label: "Past week", days: 7 },
  { label: "Past month", days: 30 },
  { label: "Past year", days: 365 },
];

export function SearchView({ onOpen }: { onOpen: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<Mode>("hybrid");
  const [sources, setSources] = useState<SourceType[]>([]);
  const [days, setDays] = useState(0);
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [submitted, setSubmitted] = useState(0);
  const debounced = useDebounced(query.trim(), 300);

  // Each new search aborts the one in flight, so a slow older response cannot replace newer results.
  useEffect(() => {
    if (debounced.length < 2) {
      setResult(null);
      setError("");
      return;
    }
    const controller = new AbortController();
    const started = performance.now();
    const updatedAfter = days ? new Date(Date.now() - days * 86_400_000).toISOString() : undefined;
    setLoading(true);
    api.search({ q: debounced, mode, sourceTypes: sources, updatedAfter }, controller.signal)
      .then((response) => {
        setResult(response);
        setElapsedMs(Math.round(performance.now() - started));
        setError("");
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [debounced, mode, sources, days, submitted]);

  function toggle(source: SourceType) {
    setSources((current) => current.includes(source)
      ? current.filter((s) => s !== source)
      : [...current, source].sort());
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    setSubmitted((n) => n + 1);
  }

  return (
    <>
      <form className="search" onSubmit={submit} role="search">
        <input autoFocus value={query} onChange={(e) => setQuery(e.target.value)}
          placeholder="Search everything…" aria-label="Search query" />
        <div className="segmented" role="radiogroup" aria-label="Retrieval mode">
          {MODES.map((m) => (
            <button type="button" key={m} role="radio" aria-checked={mode === m}
              className={mode === m ? "active" : ""} onClick={() => setMode(m)}>{m}</button>
          ))}
        </div>
      </form>
      <div className="filters">
        {SOURCE_TYPES.map((source) => (
          <button type="button" key={source} aria-pressed={sources.includes(source)}
            className={`chip ${sources.includes(source) ? "on" : ""}`} onClick={() => toggle(source)}>
            {source}
          </button>
        ))}
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Updated within">
          {WINDOWS.map((w) => <option key={w.days} value={w.days}>{w.label}</option>)}
        </select>
      </div>

      {error && <div className="notice error" role="alert">{error}</div>}
      {result && !error && (
        <p className="meta">
          {result.hits.length} result{result.hits.length === 1 ? "" : "s"} · {elapsedMs} ms
          {result.cached && <span className="tag">cached</span>}
          {loading && <span className="tag">updating…</span>}
        </p>
      )}
      {!result && loading && <div className="skeleton" aria-busy />}
      {result && result.hits.length === 0 && !loading && (
        <div className="empty">
          <h2>No matches</h2>
          <p>{mode === "keyword"
            ? "Keyword mode needs every term in one passage. Try hybrid or semantic for paraphrases."
            : "Try fewer filters, another wording, or import more documents."}</p>
        </div>
      )}
      {!result && !loading && debounced.length < 2 && (
        <div className="empty">
          <h2>Search your library</h2>
          <p>Hybrid mode blends exact keyword matches with semantic similarity.</p>
        </div>
      )}
      <div className="results">
        {result?.hits.map((hit) => (
          <article key={hit.chunk_id}>
            <div className="hit-meta">
              <span className="tag">{hit.source_type}</span>
              <small title="Score">{hit.score.toFixed(4)}</small>
            </div>
            <button type="button" className="link" onClick={() => onOpen(hit.document_id)}>
              <h2>{hit.title}{hit.heading && <span className="heading"> · {hit.heading}</span>}</h2>
            </button>
            {/* The API HTML-escapes snippet text and adds only <mark> tags. */}
            <p dangerouslySetInnerHTML={{ __html: hit.snippet }} />
          </article>
        ))}
      </div>
    </>
  );
}
