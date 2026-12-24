"use client";
import { useEffect, useState } from "react";
import * as api from "../lib/api";
import { errorMessage, type Notify } from "../lib/hooks";
import type { DocumentRecord } from "../lib/types";
import type { Library } from "../lib/useLibrary";
import { formatDate } from "./DocumentsView";
import { StatusBadge } from "./StatusBadge";

type Props = { id: string; library: Library; notify: Notify; onOpen: (id: string) => void; onClose: () => void };

export function DocumentDrawer({ id, library, notify, onOpen, onClose }: Props) {
  const summary = library.items.find((d) => d.id === id);
  const [detail, setDetail] = useState<DocumentRecord | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [uploaded, setUploaded] = useState<number | null>(null);

  // Refetch when the live list reports a new status or version for this document.
  useEffect(() => {
    let current = true;
    api.getDocument(id)
      .then((doc) => { if (current) { setDetail(doc); setError(""); } })
      .catch((e) => { if (current) setError(errorMessage(e)); });
    return () => { current = false; };
  }, [id, summary?.status, summary?.version]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const doc = detail ? { ...detail, ...(summary ?? {}), chunk_count: detail.chunk_count } : summary;

  async function act(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (e) {
      notify(errorMessage(e), "error");
    } finally {
      setBusy(false);
      setUploaded(null);
    }
  }

  const reindex = () => act(async () => {
    library.upsert(await api.reindex(id));
    notify("Reindex queued");
  });

  const remove = () => {
    if (!doc || !window.confirm(`Delete “${doc.title}”? It will disappear from search immediately.`)) return;
    void act(async () => {
      await api.removeDocument(id);
      library.forget(id);
      library.refreshStats();
      notify("Document deleted");
      onClose();
    });
  };

  const newVersion = (file: File) => act(async () => {
    if (!doc) return;
    const next = await api.uploadVersion(id, file, doc.source_type, setUploaded);
    library.upsert(next);
    notify(`Version ${next.version} queued`);
  });

  const nearDuplicates = doc?.metadata?.near_duplicates ?? [];
  return (
    <div className="overlay" onClick={onClose}>
      <aside className="drawer" role="dialog" aria-modal aria-label="Document details"
        onClick={(e) => e.stopPropagation()}>
        <header>
          <h2>{doc?.title ?? "Loading…"}</h2>
          <button type="button" className="ghost" onClick={onClose} aria-label="Close">✕</button>
        </header>
        {error && !doc && <div className="notice error" role="alert">{error}</div>}
        {doc && (
          <>
            <StatusBadge status={doc.status} progress={library.progress[id]} />
            {doc.status === "failed" && doc.error && <pre className="error-box">{doc.error}</pre>}
            <dl>
              <dt>Source</dt><dd>{doc.source_type}</dd>
              <dt>Version</dt><dd>v{doc.version}</dd>
              <dt>Chunks</dt><dd>{doc.chunk_count ?? "—"}</dd>
              <dt>Added</dt><dd>{formatDate(doc.created_at)}</dd>
              <dt>Updated</dt><dd>{formatDate(doc.updated_at)}</dd>
              {doc.source_uri && <><dt>Source URL</dt><dd className="wrap">{doc.source_uri}</dd></>}
            </dl>
            {nearDuplicates.length > 0 && (
              <section>
                <h3>Near-duplicates</h3>
                <ul className="plain">
                  {nearDuplicates.map((d) => (
                    <li key={d.id}>
                      <button type="button" className="link" onClick={() => onOpen(d.id)}>{d.title}</button>
                      <small> {d.distance} bit{d.distance === 1 ? "" : "s"} apart</small>
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {uploaded !== null && (
              <progress value={uploaded} max={1} aria-label="Upload progress" />
            )}
            <div className="actions">
              <label className={`button ghost ${busy ? "disabled" : ""}`}>
                Upload new version
                <input type="file" hidden disabled={busy} onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void newVersion(file);
                }} />
              </label>
              <button type="button" className="ghost" disabled={busy} onClick={() => void reindex()}>Reindex</button>
              <button type="button" className="danger" disabled={busy} onClick={remove}>Delete</button>
            </div>
          </>
        )}
      </aside>
    </div>
  );
}
