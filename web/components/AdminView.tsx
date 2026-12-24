"use client";
import { useState } from "react";
import * as api from "../lib/api";
import { errorMessage, type Notify } from "../lib/hooks";

export function AdminView({ notify }: { notify: Notify }) {
  const [busy, setBusy] = useState(false);

  async function rebuild() {
    if (!window.confirm("Re-parse and re-embed every document? Search keeps serving the old chunks meanwhile.")) return;
    setBusy(true);
    try {
      const { queued } = await api.rebuildIndex();
      notify(`${queued} documents queued for reindexing`);
    } catch (e) {
      notify(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h1>Index administration</h1>
      <p>
        Rebuild re-parses every document and replaces all chunks, which is needed after a chunking or
        embedding-model change. The admin role is required.
      </p>
      <button type="button" disabled={busy} onClick={() => void rebuild()}>
        {busy ? "Queuing…" : "Rebuild index"}
      </button>
    </section>
  );
}
