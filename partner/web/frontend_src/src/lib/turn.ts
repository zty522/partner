// Normalisation of GET /api/chat/<conv> messages into the unified BubbleView.
//
// The backend projects every record (new or historical, direct/iteration/CUA/
// guard) into `messages[].bubble` (schema_version=1).  The UI consumes ONLY
// that field; legacy compatible fields are intentionally ignored here.
import type {
  BubbleAttachment,
  BubbleCua,
  BubbleFlow,
  BubbleFlowEvent,
  BubbleFlowEventDetail,
  BubbleFlowType,
  BubbleImage,
  BubblePlanBlock,
  BubbleTraceItem,
  BubbleView,
  CuaAction,
  RawTurnMessage,
} from "./api";

export type {
  BubbleAttachment,
  BubbleFlow,
  BubbleFlowEvent,
  BubbleFlowEventDetail,
  BubbleFlowType,
  BubbleImage,
  BubblePlanBlock,
  BubbleTraceItem,
  BubbleView,
} from "./api";

export interface ChatItem extends BubbleView {
  key: string;
  /** Compatibility alias for message_id (retry/finalize callers). */
  id: string;
}

export const FLOW_LABELS: Record<BubbleFlowType, string> = {
  direct: "对话",
  iteration: "工作",
  computer_use: "电脑操作",
  guard: "安全边界",
};

export const FLOW_ROLES: Record<BubbleFlowType, string> = {
  direct: "对话/回复",
  iteration: "工作",
  computer_use: "电脑操作",
  guard: "安全边界",
};

export function flowLabel(flow: BubbleFlowType | string | null | undefined): string {
  return FLOW_LABELS[(flow || "direct") as BubbleFlowType] || FLOW_LABELS.direct;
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
  "error",
  "done",
]);

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : String(value);
}

function num(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function bool(value: unknown): boolean {
  return value === true;
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function attachmentsFrom(raw: unknown): BubbleAttachment[] {
  if (!Array.isArray(raw)) return [];
  const rows: BubbleAttachment[] = [];
  for (const item of raw) {
    const value = record(item);
    const url = text(value.url);
    if (!url) continue;
    rows.push({
      ...value,
      name: text(value.name) || "附件",
      size: Number(value.size) || 0,
      content_type: text(value.content_type),
      is_image: bool(value.is_image),
      url,
      sha256: text(value.sha256),
    });
  }
  return rows;
}

function imagesFrom(raw: unknown): BubbleImage[] {
  if (!Array.isArray(raw)) return [];
  const rows: BubbleImage[] = [];
  for (const item of raw) {
    const value = record(item);
    const url = text(value.url);
    if (!url) continue;
    rows.push({
      ...value,
      url,
      name: text(value.name) || "图片",
      source: text(value.source) || "attachment",
      sha256: text(value.sha256),
      action_id: text(value.action_id),
      artifact_id: text(value.artifact_id),
    });
  }
  return rows;
}

function actionsFrom(raw: unknown): CuaAction[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is CuaAction => !!item && typeof item === "object")
    .map((item) => ({ ...item }));
}

function cuaFrom(raw: unknown): BubbleCua | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const actions = actionsFrom(value.actions);
  const approvals = actionsFrom(value.approvals);
  if (!actions.length && !approvals.length) return null;
  return { ...value, session_id: text(value.session_id), actions, approvals };
}

function stringArray(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item) => item !== null && item !== undefined)
    .map((item) => (typeof item === "string" ? item : typeof item === "object" ? JSON.stringify(item) : String(item)));
}

function planBlockFrom(raw: unknown): BubblePlanBlock | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  return {
    // Preserve unknown additive fields (forward compatible).
    ...value,
    at: (value.at as string | number | null | undefined) ?? "",
    kind: text(value.kind),
    title: text(value.title),
    text: text(value.text),
    steps: stringArray(value.steps),
    flows: stringArray(value.flows),
    route: text(value.route),
    reason: text(value.reason),
    goal: text(value.goal),
  };
}

function planBlocksFrom(raw: unknown): BubblePlanBlock[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(planBlockFrom).filter((row): row is BubblePlanBlock => row !== null);
}

function eventDetailFrom(raw: unknown): BubbleFlowEventDetail {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const value = raw as Record<string, unknown>;
  return {
    ...value,
    claims: stringArray(value.claims),
    plan: stringArray(value.plan),
    steps: stringArray(value.steps),
    next_goals: stringArray(value.next_goals),
    actions: actionsFrom(value.actions),
    artifacts: Array.isArray(value.artifacts) ? [...value.artifacts] : [],
    evidence_refs: Array.isArray(value.evidence_refs) ? [...value.evidence_refs] : [],
  };
}

function flowEventFrom(raw: unknown): BubbleFlowEvent | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  return {
    ...value,
    event_id: text(value.event_id),
    event_type: text(value.event_type),
    node_id: text(value.node_id),
    label: text(value.label),
    status: text(value.status),
    started_at: (value.started_at as string | number | null | undefined) ?? "",
    finished_at: (value.finished_at as string | number | null | undefined) ?? "",
    duration_ms: num(value.duration_ms),
    attempt: num(value.attempt),
    summary: text(value.summary),
    error: text(value.error),
    detail: eventDetailFrom(value.detail),
  };
}

function flowEventsFrom(raw: unknown): BubbleFlowEvent[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(flowEventFrom).filter((row): row is BubbleFlowEvent => row !== null);
}

function flowFrom(raw: unknown): BubbleFlow | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  const events = flowEventsFrom(value.events);
  const rawCount = num(value.event_count);
  return {
    ...value,
    flow_id: text(value.flow_id),
    name: text(value.name),
    flow_type: text(value.flow_type),
    version: (value.version as string | number | null | undefined) ?? "",
    label: text(value.label),
    status: text(value.status),
    started_at: (value.started_at as string | number | null | undefined) ?? "",
    finished_at: (value.finished_at as string | number | null | undefined) ?? "",
    duration_ms: num(value.duration_ms),
    planned: bool(value.planned),
    event_count: rawCount ?? events.length,
    events,
  };
}

function flowsFrom(raw: unknown): BubbleFlow[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(flowFrom).filter((row): row is BubbleFlow => row !== null);
}

function traceFrom(raw: unknown): BubbleTraceItem[] {
  if (!Array.isArray(raw)) return [];
  const items: BubbleTraceItem[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const item = entry as Record<string, unknown>;
    const kind = text(item.type).trim().toLowerCase();
    if (kind === "plan" || (!kind && item.plan && typeof item.plan === "object")) {
      const plan = planBlockFrom(item.plan);
      if (plan) items.push({ ...item, type: "plan", plan });
      continue;
    }
    if (kind === "flow" || (!kind && item.flow && typeof item.flow === "object")) {
      const flow = flowFrom(item.flow);
      if (flow) items.push({ ...item, type: "flow", flow });
    }
  }
  return items;
}

export function bubbleFrom(raw: unknown): BubbleView | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const role = value.role === "user" ? "user" : "assistant";
  const flow = ["direct", "iteration", "computer_use", "guard"].includes(text(value.flow_type))
    ? (text(value.flow_type) as BubbleFlowType)
    : "direct";
  const status = ["running", "done", "error", "cancelled"].includes(text(value.status))
    ? (text(value.status) as BubbleView["status"])
    : "done";
  const progress = record(value.progress);
  const finalText = text(value.final_text ?? value.text);
  const artifacts = Array.isArray(value.artifacts)
    ? value.artifacts.filter((a) => a && typeof a === "object").map((a) => {
        const item = a as Record<string, unknown>;
        return {
          ...item,
          name: text(item.name) || "产物",
          url: text(item.url ?? item.download_url),
          kind: text(item.kind),
          size_bytes: num(item.size_bytes ?? item.byte_size) ?? 0,
          sha256: text(item.sha256),
          verified: bool(item.verified),
          source_stage: text(item.source_stage),
        };
      })
    : [];
  const traceVersion = num(value.trace_version);
  return {
    // Keep unknown additive fields (forward compatible): known fields below
    // override, everything else on the raw bubble survives normalization.
    ...value,
    schema_version: Number(value.schema_version) || 1,
    message_id: text(value.message_id ?? value.id),
    role,
    flow_type: flow,
    title: text(value.title),
    final_text: finalText,
    text: finalText,
    ts: text(value.ts),
    status,
    error: text(value.error),
    elapsed: num(value.elapsed ?? value.elapsed_seconds),
    model: text(value.model),
    steps: Array.isArray(value.steps)
      ? value.steps.filter((s) => s && typeof s === "object").map((s) => {
          const step = s as Record<string, unknown>;
          return {
            ...step,
            ts: text(step.ts),
            label: text(step.label ?? step.name ?? step.event_id),
            detail: text(step.detail ?? step.message),
            status: text(step.status).toLowerCase(),
            event_id: text(step.event_id),
            kind: text(step.kind) || "step",
            cua: step.cua && typeof step.cua === "object" ? (step.cua as CuaAction) : null,
          };
        })
      : [],
    progress: {
      ...progress,
      status: text(progress.status),
      current_event_id: text(progress.current_event_id),
      completed_events: Array.isArray(progress.completed_events)
        ? progress.completed_events.length
        : Number(progress.completed_events) || 0,
      phase_label: text(progress.phase_label),
    },
    artifacts,
    attachments: attachmentsFrom(value.attachments),
    images: imagesFrom(value.images),
    cua: cuaFrom(value.cua),
    job_id: text(value.job_id),
    kind: text(value.kind),
    extra: record(value.extra),
    trace_version: traceVersion === null ? undefined : traceVersion,
    plan: planBlocksFrom(value.plan),
    flows: flowsFrom(value.flows),
    trace: traceFrom(value.trace),
    internal_flows: flowsFrom(value.internal_flows),
  };
}

export function normalizeMessage(raw: RawTurnMessage, index: number): ChatItem {
  const message = record(raw);
  const bubble = bubbleFrom(message.bubble);
  if (!bubble) {
    // Strict BubbleView consumer: ignore legacy text/extra if a server did not
    // project a bubble.  Render an empty direct view instead of branching on
    // old shapes.  (The backend projects every message; this is a safety net.)
    const role = message.role === "user" ? "user" : "assistant";
    const id = text(message.message_id ?? message.id) || `msg-${index}`;
    return {
      schema_version: 1,
      message_id: id,
      id,
      key: id,
      role,
      flow_type: "direct",
      title: "对话",
      final_text: "",
      text: "",
      ts: text(message.ts),
      status: "done",
      error: "",
      elapsed: null,
      model: "",
      steps: [],
      progress: { status: "", current_event_id: "", completed_events: 0, phase_label: "" },
      artifacts: [],
      attachments: [],
      images: [],
      cua: null,
      job_id: "",
      kind: "",
      extra: {},
      plan: [],
      flows: [],
      trace: [],
      internal_flows: [],
    };
  }
  const id = bubble.message_id || `msg-${index}`;
  return { ...bubble, message_id: id, id, key: id };
}

export function normalizeConversation(raw: {
  messages?: RawTurnMessage[] | null;
}): ChatItem[] {
  const rows = Array.isArray(raw.messages) ? raw.messages : [];
  return rows.map((message, index) => normalizeMessage(message || {}, index));
}

export function isPending(item: ChatItem): boolean {
  if (item.status === "running") return true;
  return (item.cua?.approvals?.length || 0) > 0;
}

const STATUS_LINE = /^工作(已)?(完成|失败|取消|执行|开始|正在|准备|排队)/;
const OUTPUT_DECLARATION = /【(?:业务)?产出】|^\s*产物[：:]/m;

// Display-only cleanup: never written back to the record.  Drops the legacy
// "工作已完成（用时…）" status header (the flow header carries state now) and
// avoids a contradictory "未登记产物" line when artifacts/output are present.
export function cleanBubbleText(raw: string, artifacts: Array<{ name?: string }> = []): string {
  let lines = String(raw || "").split("\n");
  const first = (lines[0] || "").trim();
  if (first && STATUS_LINE.test(first)) lines = lines.slice(1);
  const declaresOutput = OUTPUT_DECLARATION.test(lines.join("\n"));
  if (artifacts.length > 0 || declaresOutput) {
    lines = lines.filter((line) => line.trim() !== "本次运行没有登记产物。");
  }
  if (artifacts.length > 0) {
    lines = lines.filter(
      (line) => line.trim() !== "产物：" && !/^\s*-\s*\[[^\]]+\]\([^)]*\)\s*$/.test(line),
    );
  }
  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

export function bubbleCopyText(item: BubbleView): string {
  // User text is never cleaned: a message that happens to start with
  // "工作已完成…" is still the user's own words.
  if (item.role === "user") return String(item.final_text || "").trim();
  return cleanBubbleText(item.final_text || "", item.artifacts || []);
}

export function makePendingBubble(message = ""): ChatItem {
  return {
    schema_version: 1,
    message_id: "pending-assistant",
    id: "pending-assistant",
    key: "pending-assistant",
    role: "assistant",
    flow_type: "direct",
    title: "对话",
    final_text: "",
    text: "",
    ts: new Date().toISOString(),
    status: "running",
    error: "",
    elapsed: null,
    model: "",
    steps: [],
    progress: { status: "queued", current_event_id: "", completed_events: 0, phase_label: "" },
    artifacts: [],
    attachments: [],
    images: [],
    cua: null,
    job_id: "",
    kind: "",
    extra: { pending_message: message },
    plan: [],
    flows: [],
    trace: [],
    internal_flows: [],
  };
}

export interface LiveCuaState {
  actions: CuaAction[];
  approvals: CuaAction[];
}

function actionScreenshotUrl(action: CuaAction): string {
  const explicit = text(action.screenshot_url);
  if (explicit) return explicit;
  if (action.action_id && (action.screenshot_sha256 || action.screenshot)) {
    const ts = action.finished_at ?? action.screenshot_sha256 ?? action.action_id;
    return `/api/cua/actions/${encodeURIComponent(action.action_id)}/screenshot?ts=${encodeURIComponent(String(ts))}`;
  }
  return "";
}

export function applyLiveCua(bubble: BubbleView, live: LiveCuaState | null | undefined, messageId: string): BubbleView {
  if (!live) return bubble;
  const session = `cua:${messageId}`;
  const matchingActions = (live.actions || []).filter((row) => text(row.session_id) === session);
  const matchingApprovals = (live.approvals || []).filter((row) => {
    const label = text(row.session_id);
    if (label === session) return true;
    // Unlabelled legacy approvals only attach to a running/CUA bubble, never
    // to every historical assistant bubble in the thread.
    return !label.startsWith("cua:") && (bubble.flow_type === "computer_use" || bubble.status === "running");
  });
  if (!matchingActions.length && !matchingApprovals.length) return bubble;

  const mergedActions = new Map<string, CuaAction>();
  for (const action of [...(bubble.cua?.actions || []), ...matchingActions]) {
    if (action && action.action_id) mergedActions.set(action.action_id, { ...action });
  }
  const mergedApprovals = new Map<string, CuaAction>();
  for (const approval of [...(bubble.cua?.approvals || []), ...matchingApprovals]) {
    if (approval && approval.action_id) mergedApprovals.set(approval.action_id, { ...approval });
  }
  const actions = Array.from(mergedActions.values());
  const approvals = Array.from(mergedApprovals.values()).filter(
    (row) => !actions.some((action) => action.action_id === row.action_id && action.decided_at),
  );

  const images = [...(bubble.images || [])];
  const seen = new Set(images.map((image) => image.url));
  for (const action of actions) {
    const url = actionScreenshotUrl(action);
    if (url && !seen.has(url)) {
      seen.add(url);
      images.push({
        url,
        name: `${text(action.app) || "desktop"}-${text(action.action) || "screenshot"}.png`,
        source: "cua",
        sha256: text(action.screenshot_sha256),
        action_id: text(action.action_id),
      });
    }
  }

  const hasCua = actions.length > 0 || approvals.length > 0;
  return {
    ...bubble,
    flow_type: hasCua ? "computer_use" : bubble.flow_type,
    title: hasCua && bubble.flow_type !== "computer_use" ? "电脑操作" : bubble.title,
    images,
    cua: hasCua
      ? {
          ...(bubble.cua || {}),
          session_id: session,
          actions,
          approvals,
        }
      : bubble.cua,
  };
}
/**
 * Conversation titles are user data, but the UI must not show "协议 vN /
 * 协议版本" chrome (2026-12-17 round 3).  Display-only mapping: stored titles
 * and API data stay untouched.
 */
export function displayConversationTitle(value: unknown): string {
  const raw = String(value ?? "").trim() || "新对话";
  return raw
    .replace(/协议版本/g, "规则版本")
    .replace(/协议\s*v(\d+)/gi, "规则 v$1")
    .replace(/协议/g, "规则");
}
