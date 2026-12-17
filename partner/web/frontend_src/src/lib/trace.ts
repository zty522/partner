// Unified trace resolution + legacy fallback for the "计划 + Flow 框 + 事件"
// bubble (2026-12-17).
//
// New API payloads carry `trace` in display order (plan blocks and flow boxes).
// Older payloads (and old fixtures) only have `steps` and/or `cua`; they are
// synthesized client-side with the same mapping as the backend fallback:
//   - legacy `steps` -> one flow named `legacy` / label 历史记录, one event per
//     step;
//   - CUA actions that are not attached to a step -> one `computer_use.run`
//     event carrying the actions;
//   - CUA actions only (no steps) -> one `computer_use` flow + one run event;
//   - neither -> no trace.
import { fmtClock, toDate } from "./labels";
import type {
  BubbleFlow,
  BubbleFlowEvent,
  BubbleFlowEventDetail,
  BubblePlanBlock,
  BubbleStep,
  BubbleTraceItem,
  BubbleView,
  CuaAction,
} from "./api";

export const LEGACY_FLOW_NAME = "legacy";
export const LEGACY_FLOW_LABEL = "历史记录";
export const LEGACY_RUN_EVENT_ID = "cua-run";
export const COMPUTER_USE_FLOW_NAME = "computer_use";
export const COMPUTER_USE_FLOW_LABEL = "电脑操作";
export const COMPUTER_USE_RUN_EVENT = "computer_use.run";

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : String(value);
}

function oneLine(value: unknown, max = 140): string {
  const valueText = text(value).replace(/\s+/g, " ").trim();
  if (!valueText) return "";
  return valueText.length > max ? `${valueText.slice(0, max)}…` : valueText;
}

function timeMs(value: unknown): number | null {
  const date = toDate(value as string | number | null | undefined);
  return date ? date.getTime() : null;
}

// ---------------------------------------------------------------------------
// Legacy fallback synthesis
// ---------------------------------------------------------------------------

function stepToEvent(
  step: BubbleStep,
  index: number,
  bubbleStatus: string,
): { event: BubbleFlowEvent; actionId: string } {
  const cua = step.cua && typeof step.cua === "object" ? step.cua : null;
  const detail: BubbleFlowEventDetail = {};
  const textDetail = text(step.detail);
  if (textDetail) detail.text = textDetail;
  if (cua) detail.actions = [{ ...cua }];
  const kind = text(step.kind);
  // Same mapping as the backend fallback: plain steps without a raw
  // event_type become `legacy.step`; non-step kinds keep their kind.
  const rawType = text(step.event_type) || (kind && kind !== "step" ? kind : "legacy.step");
  const rawStatus = text(step.status).toLowerCase();
  const status = rawStatus || (["running", "error", "cancelled"].includes(bubbleStatus) ? bubbleStatus : "done");
  const firstLine = textDetail.split(/\r?\n/)[0] || "";
  const summary = oneLine(firstLine || step.label);
  let error = text(step.error);
  if (!error && ["failed", "error", "blocked", "expired", "timeout", "timed_out", "denied"].includes(status)) {
    error = oneLine(firstLine) || "failed";
  }
  if (error) detail.error = error;
  const event: BubbleFlowEvent = {
    // Preserve any extra legacy step fields (node_id/event_type/kind/...).
    ...step,
    event_id: text(step.event_id) || `step-${index + 1}`,
    event_type: rawType,
    node_id: text(step.node_id) || kind,
    label: text(step.label) || `步骤 ${index + 1}`,
    status,
    started_at: step.ts || "",
    finished_at: "",
    duration_ms: null,
    attempt: 1,
    summary,
    error,
    detail,
  };
  return { event, actionId: cua ? text(cua.action_id) : "" };
}

function runStatus(bubble: BubbleView, actions: CuaAction[]): string {
  const statuses = actions.map((action) => text(action.status).toLowerCase());
  if (statuses.some((s) => ["failed", "error", "blocked", "expired", "timeout", "timed_out", "denied"].includes(s))) {
    return "failed";
  }
  if (statuses.some((s) => ["pending", "pending_approval", "approved", "queued", "running"].includes(s))) return "running";
  if (statuses.some((s) => ["cancelled", "canceled", "stopping", "stopped"].includes(s))) return "cancelled";
  if (
    statuses.length &&
    statuses.every((s) => ["done", "completed", "complete", "ok", "success", "succeeded", "final", "finalized"].includes(s))
  ) {
    return "done";
  }
  return bubble.status === "running" ? "running" : bubble.status || "done";
}

function runEventFromCua(bubble: BubbleView, actions: CuaAction[]): BubbleFlowEvent {
  const starts = actions.map((action) => timeMs(action.created_at)).filter((v): v is number => v !== null);
  const ends = actions.map((action) => timeMs(action.finished_at)).filter((v): v is number => v !== null);
  const elapsed = actions.reduce((sum, action) => {
    const ms = Number(action.elapsed_ms);
    return Number.isFinite(ms) && ms > 0 ? sum + ms : sum;
  }, 0);
  let duration: number | null = null;
  if (starts.length && ends.length) duration = Math.max(0, Math.max(...ends) - Math.min(...starts));
  else if (elapsed > 0) duration = elapsed;
  const error = actions.map((action) => text(action.error)).find(Boolean) || "";
  const sessionId = text(bubble.cua?.session_id);
  const detail: BubbleFlowEventDetail = { actions: actions.map((action) => ({ ...action })) };
  if (error) detail.error = error;
  if (sessionId) detail.cua_session_id = sessionId;
  return {
    event_id: LEGACY_RUN_EVENT_ID,
    event_type: COMPUTER_USE_RUN_EVENT,
    node_id: "computer_use",
    label: "执行电脑操作",
    status: runStatus(bubble, actions),
    started_at: starts.length ? new Date(Math.min(...starts)).toISOString() : bubble.ts || "",
    finished_at: ends.length ? new Date(Math.max(...ends)).toISOString() : "",
    duration_ms: duration,
    attempt: 1,
    summary: `${actions.length} 条电脑操作`,
    error,
    detail,
  };
}

function bubbleElapsedMs(bubble: BubbleView): number | null {
  if (bubble.elapsed === null || bubble.elapsed === undefined) return null;
  const seconds = Number(bubble.elapsed);
  return Number.isFinite(seconds) && seconds >= 0 ? Math.round(seconds * 1000) : null;
}

function legacyStepsFlow(bubble: BubbleView, events: BubbleFlowEvent[]): BubbleFlow {
  const first = events[0];
  const last = events[events.length - 1];
  const running = bubble.status === "running";
  return {
    flow_id: LEGACY_FLOW_NAME,
    name: LEGACY_FLOW_NAME,
    flow_type: bubble.flow_type,
    version: "",
    label: LEGACY_FLOW_LABEL,
    status: bubble.status,
    started_at: first?.started_at || bubble.ts || "",
    finished_at: running ? "" : last?.finished_at || last?.started_at || bubble.ts || "",
    duration_ms: bubbleElapsedMs(bubble),
    planned: false,
    event_count: events.length,
    events,
  };
}

function legacyCuaFlow(bubble: BubbleView, runEvent: BubbleFlowEvent): BubbleFlow {
  const running = bubble.status === "running";
  const elapsed = bubbleElapsedMs(bubble);
  return {
    flow_id: COMPUTER_USE_FLOW_NAME,
    name: COMPUTER_USE_FLOW_NAME,
    flow_type: "computer_use",
    version: "",
    label: COMPUTER_USE_FLOW_LABEL,
    status: bubble.status,
    started_at: runEvent.started_at || bubble.ts || "",
    finished_at: running ? "" : runEvent.finished_at || bubble.ts || "",
    duration_ms: elapsed ?? (runEvent.duration_ms ?? null),
    planned: false,
    event_count: 1,
    events: [runEvent],
  };
}

/**
 * Synthesize a trace for payloads that predate `trace`/`flows`/`plan`.
 * Exported for tests and for callers that need the fallback without rendering.
 */
export function synthesizeLegacyTrace(bubble: BubbleView): BubbleTraceItem[] {
  const steps = Array.isArray(bubble.steps) ? bubble.steps : [];
  const cuaActions = Array.isArray(bubble.cua?.actions)
    ? bubble.cua!.actions.filter((action) => action && typeof action === "object")
    : [];
  const events: BubbleFlowEvent[] = [];
  const attached = new Set<string>();
  steps.forEach((step, index) => {
    if (!step || typeof step !== "object") return;
    const { event, actionId } = stepToEvent(step as BubbleStep, index, bubble.status);
    if (actionId) attached.add(actionId);
    events.push(event);
  });
  const hasSteps = events.length > 0;
  const unattached = cuaActions.filter((action) => !attached.has(text(action.action_id)));
  // "none attached" -> one run event carrying every cua action; when some
  // steps already embed their own action, only the remaining actions are added.
  const runActions = attached.size === 0 ? cuaActions : unattached;
  if (runActions.length) events.push(runEventFromCua(bubble, runActions));
  if (!events.length) return [];
  if (!hasSteps) {
    // CUA only: one computer_use flow with a single computer_use.run event.
    return [{ type: "flow", flow: legacyCuaFlow(bubble, events[0]) }];
  }
  return [{ type: "flow", flow: legacyStepsFlow(bubble, events) }];
}

/**
 * Resolve the ordered trace to render.
 *  - `trace` wins (display order, plans can sit before/between/after flows);
 *  - otherwise `plan` blocks then `flows` (best effort without ordering);
 *  - `internal_flows` alone render nothing and suppress the legacy fallback;
 *  - otherwise legacy `steps`/`cua` are synthesized.
 */
export function resolveBubbleTrace(bubble: BubbleView): BubbleTraceItem[] {
  const trace = Array.isArray(bubble.trace) ? bubble.trace : [];
  const plans = Array.isArray(bubble.plan) ? bubble.plan : [];
  const flows = Array.isArray(bubble.flows) ? bubble.flows : [];
  const internal = Array.isArray(bubble.internal_flows) ? bubble.internal_flows : [];
  if (trace.length) return trace;
  if (plans.length || flows.length) {
    const items: BubbleTraceItem[] = [];
    for (const plan of plans) items.push({ type: "plan", plan });
    for (const flow of flows) items.push({ type: "flow", flow });
    return items;
  }
  if (internal.length) return [];
  return synthesizeLegacyTrace(bubble);
}

// ---------------------------------------------------------------------------
// Counts
// ---------------------------------------------------------------------------

export function flowEventCount(flow: BubbleFlow): number {
  if (Array.isArray(flow.events)) return flow.events.length;
  const value = Number(flow.event_count);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

export function traceCounts(trace: BubbleTraceItem[]): { flows: number; events: number } {
  let flows = 0;
  let events = 0;
  for (const item of trace) {
    if (item && item.type === "flow" && item.flow) {
      flows += 1;
      events += flowEventCount(item.flow);
    }
  }
  return { flows, events };
}

export function traceSummaryText(counts: { flows: number; events: number }): string {
  if (counts.flows > 0) return `${counts.flows} 个 flow · ${counts.events} 个事件`;
  if (counts.events > 0) return `${counts.events} 个事件`;
  return "";
}

// ---------------------------------------------------------------------------
// Display helpers (formatting / labels / stable keys)
// ---------------------------------------------------------------------------

export const PLAN_KIND_TITLES: Record<string, string> = {
  entry: "本轮计划",
  round: "下一轮计划",
  route: "下一步决策",
};

export function planBlockTitle(plan: BubblePlanBlock): string {
  const kind = text(plan.kind).trim().toLowerCase();
  const title = text(plan.title).trim();
  if (title && title !== kind) return title;
  return PLAN_KIND_TITLES[kind] || title || "计划";
}

export const FLOW_NAME_LABELS: Record<string, string> = {
  direct: "直接回复",
  direct_answer: "直接回复",
  iteration: "项目迭代",
  project_iteration: "项目迭代",
  computer_use: "电脑操作",
  guard: "自进化/安全边界",
  self_evolution_guard: "自进化/安全边界",
  quick_action: "快速执行",
  research_brief: "调研简报",
  research_explain: "调研解释",
  learning_improvement_cycle: "学习改进",
  legacy: "历史记录",
};

export function flowBoxName(flow: BubbleFlow): string {
  return text(flow.name).trim() || text(flow.flow_type).trim() || "flow";
}

export function flowDisplayLabel(flow: BubbleFlow): string {
  const explicit = text(flow.label).trim();
  if (explicit) return explicit;
  for (const key of [flow.name, flow.flow_type]) {
    const label = FLOW_NAME_LABELS[text(key).trim()];
    if (label) return label;
  }
  return "";
}

const FLOW_STATUS_LABELS: Record<string, string> = {
  running: "运行中",
  active: "运行中",
  in_progress: "运行中",
  working: "运行中",
  preparing: "准备中",
  planning: "规划中",
  pending: "进行中",
  queued: "排队中",
  waiting: "等待中",
  retry_scheduled: "等待重试",
  suspended_waiting: "等待中",
  assigned: "已派发",
  dispatched: "已派发",
  suspended: "已挂起",
  stopping: "停止中",
  stopped: "已停止",
  planned: "已计划",
  done: "已完成",
  completed: "已完成",
  complete: "已完成",
  final: "已完成",
  finalized: "已完成",
  ok: "已完成",
  success: "已完成",
  succeeded: "已完成",
  error: "失败",
  failed: "失败",
  cancelled: "已取消",
  canceled: "已取消",
  skipped: "已跳过",
  blocked: "已阻塞",
  expired: "已过期",
  timeout: "超时",
  timed_out: "超时",
};

const EVENT_STATUS_LABELS: Record<string, string> = {
  running: "进行中",
  active: "进行中",
  in_progress: "进行中",
  working: "进行中",
  preparing: "准备中",
  planning: "规划中",
  pending: "待处理",
  pending_approval: "待审批",
  queued: "排队中",
  waiting: "等待中",
  retry_scheduled: "等待重试",
  suspended_waiting: "等待中",
  suspended: "已挂起",
  assigned: "已派发",
  dispatched: "已派发",
  accepted: "已接受",
  stopping: "停止中",
  stopped: "已停止",
  planned: "已计划",
  done: "已完成",
  completed: "已完成",
  complete: "已完成",
  final: "已完成",
  finalized: "已完成",
  ok: "已完成",
  success: "已完成",
  succeeded: "已完成",
  error: "失败",
  failed: "失败",
  denied: "已拒绝",
  cancelled: "已取消",
  canceled: "已取消",
  timed_out: "超时",
  timeout: "超时",
  disconnected: "断线",
  skipped: "已跳过",
  blocked: "已阻塞",
  expired: "已过期",
};

function statusKey(value: unknown): string {
  return text(value).trim().toLowerCase();
}

export function flowStatusLabel(status: unknown): string {
  const key = statusKey(status);
  return FLOW_STATUS_LABELS[key] || text(status);
}

export function eventStatusLabel(status: unknown): string {
  const key = statusKey(status);
  return EVENT_STATUS_LABELS[key] || text(status);
}

export function statusCssKey(status: unknown): string {
  return statusKey(status).replace(/[^a-z0-9_-]+/g, "-") || "unknown";
}

export function flowVersionText(version: unknown): string {
  const raw = text(version).trim();
  if (!raw) return "";
  return /^v/i.test(raw) ? raw : `v${raw}`;
}

/** Compact duration: `420ms` / `58.0s` (one decimal from 1s up, matching the spec). */
export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "";
  const value = Number(ms);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 1000) return `${Math.round(value)}ms`;
  return `${(value / 1000).toFixed(1)}s`;
}

function isRunningStatus(status: unknown): boolean {
  return ["running", "active", "pending", "queued"].includes(statusKey(status));
}

/**
 * Flow header time text: `19:03:52–19:04:50 · 58.0s` when both endpoints are
 * known, `开始 19:03:52` while running, or just the duration.
 */
export function flowTimeText(flow: BubbleFlow): string {
  const start = fmtClock(flow.started_at);
  const end = fmtClock(flow.finished_at);
  let duration = formatDurationMs(flow.duration_ms);
  if (!duration && start && end) {
    const startMs = timeMs(flow.started_at);
    const endMs = timeMs(flow.finished_at);
    if (startMs !== null && endMs !== null && endMs >= startMs) duration = formatDurationMs(endMs - startMs);
  }
  if (start && end && !isRunningStatus(flow.status)) {
    return `${start}–${end}${duration ? ` · ${duration}` : ""}`;
  }
  if (start) return `开始 ${start}${duration ? ` · ${duration}` : ""}`;
  if (end) return `结束 ${end}${duration ? ` · ${duration}` : ""}`;
  return duration;
}

/** Stable fold key for a flow box (survives polls; keyed by flow_id). */
export function flowBoxKey(flow: BubbleFlow, index: number): string {
  return text(flow.flow_id).trim() || text(flow.name).trim() || `flow-${index}`;
}

/** Stable fold key for an event row (survives polls; keyed by event_id). */
export function flowEventKey(event: BubbleFlowEvent, flowKey: string, index: number): string {
  return text(event.event_id).trim() || `${flowKey}:${text(event.event_type).trim() || "event"}:${index}`;
}

/** One-line event header time: `19:03:52 · 420ms` (start clock and/or duration). */
export function eventTimeText(event: BubbleFlowEvent): string {
  const start = fmtClock(event.started_at);
  const duration = formatDurationMs(event.duration_ms);
  if (start && duration) return `${start} · ${duration}`;
  if (start) return start;
  if (duration) return duration;
  return fmtClock(event.finished_at);
}

/** Stringify a list-like detail field (claims/plan/steps/next_goals). */
export function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const rows: string[] = [];
  for (const item of value) {
    if (item === null || item === undefined) continue;
    const row = typeof item === "string" ? item : typeof item === "object" ? JSON.stringify(item) : String(item);
    if (row.trim()) rows.push(row);
  }
  return rows;
}
