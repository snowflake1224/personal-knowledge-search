"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "./api";
import { sleep } from "./hooks";
import type { DocumentEvent, DocumentRecord, LibraryStats, LiveState, Stage, Status } from "./types";

export type Progress = { stage: Stage; chunks?: number };
export type LibraryFilters = { q: string; status: Status | "" };

const PAGE_SIZE = 25;
const POLL_MS = 5000;

/**
 * The user's documents: one keyset-paginated list, library stats, and live indexing progress.
 * Postgres is the source of truth. Stream events only trigger refetches of the affected document,
 * and a reconnect refetches whatever may have changed while the stream was down.
 */
export function useLibrary() {
  const [items, setItems] = useState<DocumentRecord[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filters, setFilters] = useState<LibraryFilters>({ q: "", status: "" });
  const [stats, setStats] = useState<LibraryStats | null>(null);
  const [progress, setProgress] = useState<Record<string, Progress>>({});
  const [live, setLive] = useState<LiveState>("connecting");

  const itemsRef = useRef(items);
  itemsRef.current = items;
  // Responses for one document can arrive out of order; only the newest request may write.
  const fetchSeq = useRef<Record<string, number>>({});
  const listSeq = useRef(0);

  const refreshStats = useCallback(() => {
    api.libraryStats().then(setStats).catch(() => undefined);
  }, []);

  const reload = useCallback(async () => {
    const seq = ++listSeq.current;
    setLoading(true);
    try {
      const page = await api.listDocuments({ ...filters, limit: PAGE_SIZE });
      if (seq !== listSeq.current) return;
      setItems(page.items);
      setNextCursor(page.next_cursor);
      setError(null);
    } catch (e) {
      if (seq === listSeq.current) setError(e instanceof Error ? e.message : "Could not load documents");
    } finally {
      if (seq === listSeq.current) setLoading(false);
    }
  }, [filters]);

  const loadMore = useCallback(async () => {
    if (!nextCursor) return;
    const seq = listSeq.current;
    setLoading(true);
    try {
      const page = await api.listDocuments({ ...filters, cursor: nextCursor, limit: PAGE_SIZE });
      if (seq !== listSeq.current) return;
      setItems((current) => [...current, ...page.items.filter((d) => !current.some((c) => c.id === d.id))]);
      setNextCursor(page.next_cursor);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load more documents");
    } finally {
      if (seq === listSeq.current) setLoading(false);
    }
  }, [filters, nextCursor]);

  const upsert = useCallback((doc: DocumentRecord) => {
    setItems((current) => {
      const index = current.findIndex((d) => d.id === doc.id);
      if (index === -1) return [doc, ...current];
      const copy = current.slice();
      copy[index] = { ...current[index], ...doc };
      return copy;
    });
  }, []);

  const forget = useCallback((id: string) => {
    setItems((current) => current.filter((d) => d.id !== id));
    setProgress(({ [id]: _removed, ...rest }) => rest);
  }, []);

  const refreshOne = useCallback(async (id: string) => {
    const seq = (fetchSeq.current[id] ?? 0) + 1;
    fetchSeq.current[id] = seq;
    try {
      const doc = await api.getDocument(id);
      if (fetchSeq.current[id] === seq) upsert(doc);
    } catch (e) {
      if (e instanceof api.ApiError && e.status === 404 && fetchSeq.current[id] === seq) forget(id);
    }
  }, [upsert, forget]);

  const reconcile = useCallback(() => {
    refreshStats();
    itemsRef.current.filter((d) => d.status === "queued").forEach((d) => void refreshOne(d.id));
  }, [refreshStats, refreshOne]);

  const onEvent = useCallback((event: DocumentEvent) => {
    if (event.stage === "deleted") {
      forget(event.document_id);
      refreshStats();
      return;
    }
    setProgress((current) => ({ ...current, [event.document_id]: { stage: event.stage, chunks: event.chunks } }));
    if (event.stage === "queued" || event.stage === "ready" || event.stage === "failed") {
      void refreshOne(event.document_id);
      refreshStats();
    }
  }, [forget, refreshOne, refreshStats]);

  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const reconcileRef = useRef(reconcile);
  reconcileRef.current = reconcile;

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    refreshStats();
  }, [refreshStats]);

  // Live stream with exponential backoff (1 s up to 30 s) between reconnects.
  useEffect(() => {
    const controller = new AbortController();
    let delay = 1000;
    void (async () => {
      while (!controller.signal.aborted) {
        setLive("connecting");
        try {
          await api.streamEvents((frame) => {
            if (frame.event === "ready") {
              setLive("live");
              delay = 1000;
              reconcileRef.current();
            } else if (frame.event === "document") {
              onEventRef.current(JSON.parse(frame.data) as DocumentEvent);
            }
          }, controller.signal);
        } catch (e) {
          if (controller.signal.aborted) return;
          if (e instanceof api.ApiError && e.status === 401) return;
        }
        if (controller.signal.aborted) return;
        setLive("offline");
        await sleep(delay, controller.signal);
        delay = Math.min(delay * 2, 30_000);
      }
    })();
    return () => controller.abort();
  }, []);

  // Without the stream, poll documents that are still being indexed.
  useEffect(() => {
    if (live === "live") return;
    const timer = setInterval(() => {
      if (itemsRef.current.some((d) => d.status === "queued")) reconcileRef.current();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [live]);

  return {
    items, nextCursor, loading, error, filters, setFilters, stats, progress, live,
    reload, loadMore, upsert, forget, refreshOne, refreshStats,
  };
}

export type Library = ReturnType<typeof useLibrary>;
