// Normalisation of GET /api/chat/<conv> messages into the single bubble model.
//
// The documented contract nests the work payload under `extra`:
//   {id, role, ts, text, status, extra:{kind, job_id, model, elapsed_seconds,
//    steps, artifacts, progress:{current_event_id, completed_events}}}
// The deployed backend still answers with a flattened shape:
//   {message_id, role, ts, text, status, kind, job_id, artifacts, progress}
// Both are accepted here so the UI never depends on which deploy is live.

import type { CuaAction, MessageAttachment, RawArtifact, RawProgress, RawStep, RawTurnMessage } from "./api";

export type WorkState = "running" | "completed" | "failed" | "cancelled";

export interface FlowStep {
  ts: string;
  label: string;
  detail: string;
  rawDetail: string;
  status: string;
}

export interface ArtifactRow {
  artifact_id: string;
  name: string;
  kind: string;
  size_bytes: number;
  created_at: number | string | null;
  verified: boolean;
  source_stage: string;
  download_url: string;
}

export interface WorkSource {
  url: string;
  title: string;
  snippet: string;
  published: string;
}

export interface WorkExecution {
  sources: number;
  artifacts: number;
  events: number;
  failed_steps: number;
  verified: boolean;
}

export interface WorkContextBlock {
  type: string;
  title: string;
  text: string;
}

export interface WorkPresentation {
  answer: string;
  findings: string;
  sources: WorkSource[];
  artifacts: ArtifactRow[];
  execution: WorkExecution | null;
  contextBlocks: WorkContextBlock[];
}

export interface WorkInfo {
  job_id: string;
  model: string;
  elapsed_seconds: number | null;
  steps: FlowStep[];
  artifacts: ArtifactRow[];
  progress: RawProgress | null;
  state: WorkState;
  current_event: string;
  phase_label: string;
  completed_events: number | null;
  presentation: WorkPresentation | null;
}

export interface BubbleAttachment {
  name: string;
  size: number;
  contentType: string;
  isImage: boolean;
  url: string;
}

export interface CuaTrace {
  session_id: string;
  actions: CuaAction[];
}

export interface ChatItem {
  key: string;
  id: string;
  role: "user" | "assistant";
  text: string;
  ts: string;
  status: string;
  kind: "chat" | "work";
  model: string;
  work: WorkInfo | null;
  attachments?: BubbleAttachment[];
  cua?: CuaTrace | null;
}

function attachmentsFrom(raw: unknown): BubbleAttachment[] {
  if (!Array.isArray(raw)) return [];
  const rows: BubbleAttachment[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const value = item as MessageAttachment & Record<string, unknown>;
    const url = text(value.url);
    if (!url) continue;
    rows.push({
      name: text(value.name) || "附件",
      size: Number(value.size) || 0,
      contentType: text(value.content_type),
      isImage: value.is_image === true,
      url,
    });
  }
  return rows;
}

function cuaTraceFrom(raw: unknown): CuaTrace | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const actions = Array.isArray(value.actions)
    ? value.actions.filter((item): item is CuaAction => !!item && typeof item === "object")
    : [];
  if (!actions.length) return null;
  return { session_id: text(value.session_id), actions };
}

export const TERMINAL_WORK = new Set([
  "completed",
  "complete",
  "succeeded",
  "success",
  "failed",
  "blocked",
  "expired",
  "cancelled",
  "canceled",
]);

const DONE_STATUS = new Set(["completed", "complete", "succeeded", "success"]);
const FAILED_STATUS = new Set(["failed", "blocked", "expired", "error"]);
const CANCELLED_STATUS = new Set(["cancelled", "canceled", "canceling", "cancelling"]);
const RUNNING_JOB_STATUS = new Set([
  "queued",
  "waiting",
  "assigned",
  "dispatched",
  "running",
  "in_progress",
  "pending",
  "started",
]);

function text(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

function numberOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function firstOf<T>(...values: Array<T | null | undefined>): T | undefined {
  for (const value of values) {
    if (value !== null && value !== undefined) return value as T;
  }
  return undefined;
}

function stepsFrom(raw: Array<RawStep | string> | null | undefined): FlowStep[] {
  if (!Array.isArray(raw)) return [];
  const rows: FlowStep[] = [];
  for (const entry of raw) {
    if (typeof entry === "string") {
      const label = entry.trim();
      if (label) rows.push({ ts: "", label, detail: "", rawDetail: "", status: "" });
      continue;
    }
    if (!entry || typeof entry !== "object") continue;
    rows.push({
      ts: text(firstOf(entry.ts)),
      label: text(firstOf(entry.label, entry.name, entry.event_id)),
      detail: text(firstOf(entry.detail, entry.message)),
      rawDetail: text(firstOf(entry.raw_detail)),
      status: text(firstOf(entry.status)).toLowerCase(),
    });
  }
  return rows;
}

function artifactsFrom(raw: RawArtifact[] | null | undefined): ArtifactRow[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((entry): entry is RawArtifact => !!entry && typeof entry === "object")
    .map((entry) => ({
      artifact_id: text(entry.artifact_id),
      name: text(firstOf(entry.name, entry.path)) || "产物",
      kind: text(entry.kind),
      size_bytes: numberOrNull(firstOf(entry.size_bytes, entry.byte_size)) ?? 0,
      created_at: firstOf(entry.created_at) ?? null,
      verified: entry.verified === true,
      source_stage: text(entry.source_stage),
      download_url: text(entry.download_url),
    }));
}

function resolveState(messageStatus: string, progressStatus: string): WorkState {
  const ps = progressStatus.trim().toLowerCase();
  const ms = messageStatus.trim().toLowerCase();
  if (CANCELLED_STATUS.has(ps)) return "cancelled";
  if (DONE_STATUS.has(ps)) return "completed";
  if (FAILED_STATUS.has(ps)) return "failed";
  if (RUNNING_JOB_STATUS.has(ps)) return "running";
  if (CANCELLED_STATUS.has(ms)) return "cancelled";
  if (FAILED_STATUS.has(ms)) return "failed";
  if (DONE_STATUS.has(ms) || ms === "done") return "completed";
  return "running";
}

function completedEventCount(value: RawProgress["completed_events"]): number | null {
  if (Array.isArray(value)) return value.length;
  return numberOrNull(value);
}

function presentationFrom(raw: unknown): WorkPresentation | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const sources = Array.isArray(value.sources)
    ? value.sources
        .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
        .map((item) => ({
          url: text(item.url),
          title: text(item.title) || text(item.url),
          snippet: text(item.snippet),
          published: text(item.published),
        }))
    : [];
  const executionRaw = value.execution && typeof value.execution === "object"
    ? (value.execution as Record<string, unknown>) : null;
  const context = Array.isArray(value.context_blocks)
    ? value.context_blocks
        .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
        .map((item) => ({
          type: text(item.type),
          title: text(item.title),
          text: text(item.text),
        }))
    : [];
  return {
    answer: text(value.answer),
    findings: text(value.findings),
    sources,
    artifacts: [],
    execution: executionRaw ? {
      sources: numberOrNull(executionRaw.sources) ?? 0,
      artifacts: numberOrNull(executionRaw.artifacts) ?? 0,
      events: numberOrNull(executionRaw.events) ?? 0,
      failed_steps: numberOrNull(executionRaw.failed_steps) ?? 0,
      verified: executionRaw.verified === true,
    } : null,
    contextBlocks: context,
  };
}

export function normalizeMessage(raw: RawTurnMessage, index: number): ChatItem {
  const extra =
    raw.extra && typeof raw.extra === "object" ? (raw.extra as Record<string, unknown>) : {};
  const id = text(firstOf(raw.id, raw.message_id)) || `msg-${index}`;
  const role: "user" | "assistant" = raw.role === "user" ? "user" : "assistant";
  const status = text(raw.status) || "done";
  const kindText = text(firstOf(raw.kind, extra.kind)).trim();
  const progress = (firstOf(raw.progress, extra.progress as RawProgress | undefined) ||
    null) as RawProgress | null;
  const jobId = text(firstOf(raw.job_id, extra.job_id));
  const artifacts = artifactsFrom(
    firstOf(raw.artifacts, extra.artifacts as RawArtifact[] | undefined),
  );
  const isWork = kindText === "work" || (!kindText && (!!jobId || artifacts.length > 0));
  const attachments = attachmentsFrom(extra.attachments);
  const cua = cuaTraceFrom(extra.cua);
  if (!isWork) {
    return {
      key: id,
      id,
      role,
      text: text(raw.text),
      ts: text(raw.ts),
      status,
      kind: "chat",
      model: text(firstOf(raw.model, extra.model)),
      work: null,
      attachments,
      cua,
    };
  }
  const state = resolveState(status, text(progress?.status));
  return {
    key: id,
    id,
    role,
    text: text(raw.text),
    ts: text(raw.ts),
    status,
    kind: "work",
    model: text(firstOf(raw.model, extra.model)),
    work: {
      job_id: jobId,
      model: text(firstOf(raw.model, extra.model)),
      elapsed_seconds: numberOrNull(
        firstOf(raw.elapsed_seconds, extra.elapsed_seconds, progress?.elapsed_seconds),
      ),
      steps: stepsFrom(firstOf(raw.steps, extra.steps as Array<RawStep | string> | undefined)),
      artifacts,
      progress,
      state,
      current_event: text(progress?.current_event_id).trim(),
      phase_label: text((progress as Record<string, unknown> | null)?.phase_label),
      completed_events: completedEventCount(progress?.completed_events),
      presentation: presentationFrom(extra.presentation),
    },
    attachments,
    cua,
  };
}

export function normalizeConversation(raw: {
  messages?: RawTurnMessage[] | null;
}): ChatItem[] {
  const rows = Array.isArray(raw.messages) ? raw.messages : [];
  return rows.map((message, index) => normalizeMessage(message || {}, index));
}

export function isPending(item: ChatItem): boolean {
  if (item.status === "thinking" || item.status === "running") return true;
  return !!item.work && item.work.state === "running";
}


export function bubbleCopyText(item: ChatItem): string {
  const work = item.kind === "work" ? item.work : null;
  const presentation = work?.presentation;
  if (presentation) {
    const parts: string[] = [];
    if (presentation.answer.trim()) parts.push(presentation.answer.trim());
    if (presentation.findings.trim()) parts.push(presentation.findings.trim());
    if (presentation.sources.length) {
      parts.push(
        "来源：\n" +
          presentation.sources
            .map((source) => `- ${source.title || source.url} ${source.url}`)
            .join("\n"),
      );
    }
    if (parts.length) return parts.join("\n\n");
  }
  // Legacy bubbles have no structured presentation: copy the visible text only
  // (the work trace and artifact appendix live outside this string).
  return String(item.text || "").replace(/^工作(已完成|失败|已取消)[^\n]*\n*/, "").trim();
}
