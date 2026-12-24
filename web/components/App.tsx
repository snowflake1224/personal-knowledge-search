"use client";
import { useCallback, useEffect, useState } from "react";
import * as api from "../lib/api";
import { useToasts } from "../lib/hooks";
import { SOURCE_TYPES, type LiveState } from "../lib/types";
import { useLibrary } from "../lib/useLibrary";
import { AdminView } from "./AdminView";
import { AuthScreen } from "./AuthScreen";
import { DocumentDrawer } from "./DocumentDrawer";
import { DocumentsView } from "./DocumentsView";
import { ImportView } from "./ImportView";
import { SearchView } from "./SearchView";

type Phase = "checking" | "signed-out" | "signed-in";
const TABS = ["search", "documents", "import", "admin"] as const;
type Tab = (typeof TABS)[number];

const LIVE_LABEL: Record<LiveState, string> = {
  connecting: "Connecting…",
  live: "Live updates",
  offline: "Offline · polling",
};

export default function App() {
  const [phase, setPhase] = useState<Phase>("checking");

  useEffect(() => {
    api.onSessionExpired(() => setPhase("signed-out"));
    api.refreshSession().then((ok) => setPhase(ok ? "signed-in" : "signed-out"));
  }, []);

  if (phase === "checking") return <main className="splash" aria-busy>Loading…</main>;
  if (phase === "signed-out") return <AuthScreen onSignedIn={() => setPhase("signed-in")} />;
  return <Workspace onSignOut={async () => { await api.logout(); setPhase("signed-out"); }} />;
}

function Workspace({ onSignOut }: { onSignOut: () => void }) {
  const [tab, setTab] = useState<Tab>("search");
  const [openId, setOpenId] = useState<string | null>(null);
  const library = useLibrary();
  const { toasts, notify, dismiss } = useToasts();
  const close = useCallback(() => setOpenId(null), []);
  const { stats, live } = library;

  return (
    <main>
      <header className="topbar">
        <strong>Kite</strong>
        <nav>
          {TABS.map((t) => (
            <button type="button" key={t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>{t}</button>
          ))}
        </nav>
        <span className={`live is-${live}`} title="Indexing progress stream">{LIVE_LABEL[live]}</span>
        <button type="button" className="ghost" onClick={onSignOut}>Sign out</button>
      </header>
      <div className="shell">
        <aside className="sidebar">
          <h3>Library</h3>
          <p>{stats?.total ?? "—"} documents</p>
          <p>{stats?.by_status.ready ?? 0} indexed</p>
          {Boolean(stats?.by_status.queued) && <p>{stats?.by_status.queued} indexing</p>}
          {Boolean(stats?.by_status.failed) && <p className="form-error">{stats?.by_status.failed} failed</p>}
          <h3>Sources</h3>
          {SOURCE_TYPES.filter((s) => stats?.by_source[s]).map((s) => (
            <span key={s} className="tag">{s} {stats?.by_source[s]}</span>
          ))}
        </aside>
        <section className="content">
          {tab === "search" && <SearchView onOpen={setOpenId} />}
          {tab === "documents" && <DocumentsView library={library} onOpen={setOpenId} />}
          {tab === "import" && <ImportView library={library} notify={notify} onOpen={setOpenId} />}
          {tab === "admin" && <AdminView notify={notify} />}
        </section>
      </div>
      {openId && (
        <DocumentDrawer id={openId} library={library} notify={notify} onOpen={setOpenId} onClose={close} />
      )}
      <div className="toasts" aria-live="polite">
        {toasts.map((t) => (
          <button type="button" key={t.id} className={`toast ${t.tone}`} onClick={() => dismiss(t.id)}>{t.text}</button>
        ))}
      </div>
    </main>
  );
}
