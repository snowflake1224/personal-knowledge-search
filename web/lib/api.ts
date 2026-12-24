import { type Frame, parseFrames } from "./sse";
import type {
  DocumentPage, DocumentRecord, LibraryStats, SearchParams, SearchResponse, SourceType, Status,
} from "./types";

export const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:48000";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly detail?: unknown,
    readonly requestId?: string | null,
  ) {
    super(message);
  }
}

// The access token lives only in memory. The refresh token is an httpOnly cookie that page scripts
// cannot read, so a reload restores the session through /auth/refresh.
let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;
let sessionExpired = () => {};

export function onSessionExpired(handler: () => void) {
  sessionExpired = handler;
}

function describe(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? "Invalid input").join("; ");
  if (detail && typeof detail === "object" && "reason" in detail) {
    const reason = (detail as { reason: string }).reason;
    if (reason === "exact_duplicate") return "This exact content is already in your library.";
    if (reason === "unchanged_content") return "The new version is identical to the current one.";
  }
  return fallback;
}

async function toError(response: Response): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = (await response.json()).detail;
  } catch {
    detail = undefined;
  }
  let message = describe(detail, response.statusText || `Request failed (${response.status})`);
  if (response.status === 429) {
    message = `Too many requests. Try again in ${response.headers.get("Retry-After") ?? "a few"} seconds.`;
  }
  return new ApiError(response.status, message, detail, response.headers.get("X-Request-ID"));
}

/** Parallel 401s share one refresh: a rotated refresh token presented twice ends the session. */
export function refreshSession(): Promise<boolean> {
  refreshing ??= fetch(`${API}/auth/refresh`, { method: "POST", credentials: "include" })
    .then(async (response) => {
      if (!response.ok) {
        accessToken = null;
        return false;
      }
      accessToken = (await response.json()).access_token;
      return true;
    })
    .catch(() => false)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

async function request<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const headers = new Headers(init.headers);
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(API + path, { ...init, headers });
  if (response.status === 401 && !retried) {
    if (await refreshSession()) return request<T>(path, init, true);
    sessionExpired();
  }
  if (!response.ok) throw await toError(response);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

async function startSession(response: Response) {
  if (!response.ok) throw await toError(response);
  accessToken = (await response.json()).access_token;
}

export async function login(email: string, password: string) {
  await startSession(await fetch(`${API}/auth/token`, {
    method: "POST", credentials: "include", body: new URLSearchParams({ username: email, password }),
  }));
}

export async function register(email: string, password: string) {
  await startSession(await fetch(`${API}/auth/register`, {
    method: "POST", credentials: "include",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password }),
  }));
}

export async function logout() {
  accessToken = null;
  await fetch(`${API}/auth/logout`, { method: "POST", credentials: "include" }).catch(() => undefined);
}

export function listDocuments(params: { cursor?: string | null; status?: Status | ""; q?: string; limit?: number }) {
  const query = new URLSearchParams({ limit: String(params.limit ?? 25) });
  if (params.cursor) query.set("cursor", params.cursor);
  if (params.status) query.set("status", params.status);
  if (params.q) query.set("q", params.q);
  return request<DocumentPage>(`/documents?${query}`);
}

export const getDocument = (id: string) => request<DocumentRecord>(`/documents/${id}`);
export const libraryStats = () => request<LibraryStats>("/documents/stats");
export const reindex = (id: string) => request<DocumentRecord>(`/documents/${id}/reindex`, { method: "POST" });
export const removeDocument = (id: string) => request<void>(`/documents/${id}`, { method: "DELETE" });
export const rebuildIndex = () => request<{ queued: number }>("/admin/rebuild", { method: "POST" });

export function createNote(title: string, content: string) {
  return request<DocumentRecord>("/documents/note", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, content, source_type: "note" }),
  });
}

export function search(params: SearchParams, signal?: AbortSignal) {
  const query = new URLSearchParams({ q: params.q, mode: params.mode, limit: String(params.limit ?? 20) });
  params.sourceTypes.forEach((type) => query.append("source_type", type));
  if (params.updatedAfter) query.set("updated_after", params.updatedAfter);
  return request<SearchResponse>(`/search?${query}`, { signal });
}

function responseHeaders(raw: string): Headers {
  const headers = new Headers();
  for (const line of raw.trim().split(/[\r\n]+/)) {
    const colon = line.indexOf(":");
    if (colon > 0) headers.append(line.slice(0, colon).trim(), line.slice(colon + 1).trim());
  }
  return headers;
}

/** XMLHttpRequest rather than fetch: only XHR reports upload progress. */
function sendFile(path: string, form: FormData, onProgress?: (fraction: number) => void,
                  retried = false): Promise<DocumentRecord> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", API + path);
    if (accessToken) xhr.setRequestHeader("Authorization", `Bearer ${accessToken}`);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress?.(event.loaded / event.total);
    };
    xhr.onerror = () => reject(new ApiError(0, "Network error during upload"));
    xhr.onload = async () => {
      if (xhr.status === 401 && !retried) {
        if (await refreshSession()) {
          sendFile(path, form, onProgress, true).then(resolve, reject);
          return;
        }
        sessionExpired();
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText));
        return;
      }
      const body = xhr.status === 204 ? null : xhr.responseText;
      reject(await toError(new Response(body, {
        status: xhr.status, headers: responseHeaders(xhr.getAllResponseHeaders()),
      })));
    };
    xhr.send(form);
  });
}

export function uploadFile(file: File, sourceType: SourceType, onProgress?: (fraction: number) => void) {
  const form = new FormData();
  form.append("file", file);
  form.append("source_type", sourceType);
  return sendFile("/documents/upload", form, onProgress);
}

export function uploadVersion(id: string, file: File, sourceType: SourceType,
                              onProgress?: (fraction: number) => void) {
  const form = new FormData();
  form.append("file", file);
  form.append("source_type", sourceType);
  return sendFile(`/documents/${id}/versions`, form, onProgress);
}

/**
 * Reads /events with fetch instead of EventSource, because EventSource cannot send an
 * Authorization header. Resolves when the server closes the stream.
 */
export async function streamEvents(onFrame: (frame: Frame) => void, signal: AbortSignal,
                                   retried = false): Promise<void> {
  const headers = new Headers({ Accept: "text/event-stream" });
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(`${API}/events`, { headers, signal, cache: "no-store" });
  if (response.status === 401 && !retried && await refreshSession()) {
    return streamEvents(onFrame, signal, true);
  }
  if (!response.ok || !response.body) throw await toError(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const parsed = parseFrames(buffer + value);
    buffer = parsed.rest;
    parsed.frames.forEach(onFrame);
  }
}
