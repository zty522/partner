import { jobStatusLabel } from "../lib/labels";

// Turns bubble statuses ("done"/"error") and job statuses ("completed"/...)
// into one badge so the chat work bubble and the workbench never drift.
export function normalizeStatus(status: string | null | undefined): string {
  const value = String(status || "").trim().toLowerCase();
  if (value === "done") return "completed";
  if (value === "error") return "failed";
  return value || "pending";
}

export function StatusBadge({ status }: { status: string | null | undefined }) {
  const value = normalizeStatus(status);
  return <span className={"status-badge status-" + value}>{jobStatusLabel(value)}</span>;
}
