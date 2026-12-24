"use client";
import { type FormEvent, useState } from "react";
import * as api from "../lib/api";
import { errorMessage, type Notify } from "../lib/hooks";
import type { SourceType } from "../lib/types";
import type { Library } from "../lib/useLibrary";

type Upload = { key: string; name: string; progress: number; state: "uploading" | "queued" | "error";
                message?: string; documentId?: string };

const TYPES: { value: SourceType; label: string }[] = [
  { value: "file", label: "Detect from extension" },
  { value: "markdown", label: "Markdown" },
  { value: "pdf", label: "PDF" },
  { value: "bookmark", label: "Bookmark export" },
  { value: "code", label: "Source code" },
  { value: "text", label: "Plain text" },
];

type Props = { library: Library; notify: Notify; onOpen: (id: string) => void };

export function ImportView({ library, notify, onOpen }: Props) {
  const [sourceType, setSourceType] = useState<SourceType>("file");
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [dragging, setDragging] = useState(false);
  const [saving, setSaving] = useState(false);

  const patch = (key: string, change: Partial<Upload>) =>
    setUploads((all) => all.map((u) => (u.key === key ? { ...u, ...change } : u)));

  // Sequential on purpose: each file gets its own progress bar and the write rate limit is not hit
  // by one large drop.
  async function send(files: File[]) {
    const batch = files.map((file) => ({ file, key: `${file.name}-${file.size}-${Math.random()}` }));
    setUploads((all) => [
      ...batch.map(({ file, key }) => ({ key, name: file.name, progress: 0, state: "uploading" as const })),
      ...all,
    ].slice(0, 20));
    for (const { file, key } of batch) {
      try {
        const doc = await api.uploadFile(file, sourceType, (progress) => patch(key, { progress }));
        library.upsert(doc);
        patch(key, { state: "queued", progress: 1, documentId: doc.id });
      } catch (e) {
        const existing = e instanceof api.ApiError
          ? (e.detail as { document_id?: string } | undefined)?.document_id : undefined;
        patch(key, { state: "error", message: errorMessage(e), documentId: existing });
      }
    }
    library.refreshStats();
  }

  async function saveNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setSaving(true);
    try {
      const doc = await api.createNote(String(data.get("title")), String(data.get("content")));
      library.upsert(doc);
      library.refreshStats();
      form.reset();
      notify("Note saved and queued for indexing");
    } catch (e) {
      notify(errorMessage(e), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="grid">
      <section className="panel">
        <h2>Import files</h2>
        <p>PDF, Markdown, text, code, and HTML or JSON bookmark exports, up to 50 MiB each.</p>
        <label className={`dropzone ${dragging ? "dragging" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            void send(Array.from(e.dataTransfer.files));
          }}>
          <strong>Drop files here</strong>
          <span>or click to choose</span>
          <input type="file" multiple hidden onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            void send(files);
          }} />
        </label>
        <select value={sourceType} onChange={(e) => setSourceType(e.target.value as SourceType)}
          aria-label="Source type">
          {TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
        </select>
        {uploads.length > 0 && (
          <ul className="uploads">
            {uploads.map((u) => (
              <li key={u.key}>
                <span className="name">{u.name}</span>
                {u.state === "uploading" && <progress value={u.progress} max={1} />}
                {u.state === "queued" && <span>Uploaded · indexing</span>}
                {u.state === "error" && <span className="form-error">{u.message}</span>}
                {u.documentId && (
                  <button type="button" className="link" onClick={() => onOpen(u.documentId!)}>Open</button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
      <form className="panel" onSubmit={saveNote}>
        <h2>Quick note</h2>
        <input name="title" placeholder="Title" required maxLength={500} />
        <textarea name="content" placeholder="Write a note…" required />
        <button disabled={saving}>{saving ? "Saving…" : "Save note"}</button>
      </form>
    </div>
  );
}
