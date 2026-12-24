import type { Progress } from "../lib/useLibrary";
import type { Status } from "../lib/types";

const STAGE_LABEL: Record<string, string> = {
  queued: "Queued",
  parsing: "Parsing",
  embedding: "Embedding",
};

export function StatusBadge({ status, progress }: { status: Status; progress?: Progress }) {
  if (status !== "queued") {
    return <span className={`status ${status}`}>{status === "ready" ? "Ready" : "Failed"}</span>;
  }
  const stage = progress && STAGE_LABEL[progress.stage] ? progress.stage : "queued";
  const chunks = stage === "embedding" && progress?.chunks ? ` ${progress.chunks} chunks` : "";
  return (
    <span className={`status queued ${stage}`} aria-live="polite">
      <span className="spinner" aria-hidden />
      {STAGE_LABEL[stage]}{chunks}
    </span>
  );
}
