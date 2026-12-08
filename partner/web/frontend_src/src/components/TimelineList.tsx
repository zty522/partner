import type { JobTimelineEvent } from "../lib/api";
import { currentStepLabel, jobStatusLabel, timelineKindLabel, truncate } from "../lib/labels";

function parseTs(value: number | string | null | undefined): number {
  if (typeof value === "number" && Number.isFinite(value)) return value > 1e12 ? value : value * 1000;
  if (typeof value === "string" && value.trim()) {
    const numeric = Number(value);
    if (Number.isFinite(numeric) && numeric > 0) return numeric > 1e12 ? numeric : numeric * 1000;
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) return parsed;
  }
  return 0;
}

export function fmtDateTime(value: number | string | null | undefined): string {
  const ts = parseTs(value);
  if (!ts) return "—";
  const date = new Date(ts);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

// Simple, shared step list for /api/jobs/<id>/timeline.  The 管理 page and
// the chat "工作" card both render the same component, so the two views can
// never drift apart.
export function TimelineList({
  events,
  emptyText = "没有步骤记录。",
}: {
  events: JobTimelineEvent[];
  emptyText?: string;
}) {
  if (!events || events.length === 0) {
    return <p className="timeline-empty">{emptyText}</p>;
  }
  return (
    <ol className="timeline-list">
      {events.map((event, index) => {
        const toStatus = event.to_status ? jobStatusLabel(event.to_status) : "";
        const fromStatus = event.from_status ? jobStatusLabel(event.from_status) : "";
        const actor = truncate(event.actor, 26);
        return (
          <li key={String(event.seq ?? index)}>
            <time>{fmtDateTime(event.at)}</time>
            <span className="tl-kind">{timelineKindLabel(event.kind)}</span>
            <span className="tl-move">
              {fromStatus ? `${fromStatus} → ` : ""}
              {toStatus || currentStepLabel(event.kind) || "—"}
            </span>
            {actor ? <span className="tl-actor">{actor}</span> : null}
          </li>
        );
      })}
    </ol>
  );
}
