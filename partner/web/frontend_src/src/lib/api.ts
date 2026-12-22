// Minimal client for partner/web.  Every call surfaces real backend failures;
// there is no mock data in this file.

export interface Subject {
  subject_id: string;
  display_name: string;
  allowed_instances?: string[];
}

export interface BackendInfo {
  label: string;
  kind: string;
  hostname: string;
  os: string;
  python: string;
  address: string;
}

export interface SessionInfo {
  csrf_token: string;
  subject: Subject;
  backend?: BackendInfo;
}

export interface ModelOption {
  id: string;
  model: string;
  provider: string;
  label: string;
  default?: boolean;
}

export interface ModelCatalog {
  models: ModelOption[];
  default: string;
}

// API 设置（<workspace>/config/api.json）的读写契约：
// GET 只回 api_key_configured，密钥永不回显；POST 里 api_key 留空 = 保留原值。
export interface ApiProviderConfig {
  name: string;
  base_url: string;
  model: string;
  api_key_configured: boolean;
}

export interface ApiConfigState {
  default_provider: string;
  providers: ApiProviderConfig[];
}

export interface ApiProviderDraft {
  base_url: string;
  model: string;
  api_key?: string;
}

export interface ApiConfigPayload {
  default_provider: string;
  apis: Record<string, ApiProviderDraft>;
}

export interface SettingsOverview {
  ok: boolean;
  version: string;
  platform: { os: string; release: string; python: string };
  install_dir: string;
  workspace: string;
  desktop_home: string;
  conversations: { path: string; count: number; bytes: number };
  api_config: { path: string; present: boolean };
}

export interface RemoteStatus {
  state: string;
  configured: boolean;
  profile?: string;
  label?: string;
  base_url?: string;
  loopback_only?: boolean;
  separate_workspace?: boolean;
  message?: string;
  last_error?: string;
  [key: string]: unknown;
}

export interface ConversationPage {
  conversations: ConversationSummary[];
  total: number;
  offset: number;
  limit: number;
  has_more: boolean;
}

export interface ConversationSummary {
  conversation_id: string;
  title: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  last_activity_at?: string | number | null;
  last_message?: string | null;
  status?: "idle" | "running" | "error" | "done" | string;
  artifact_count?: number;
  last_job_id?: string;
  last_elapsed?: number | null;
}

export interface RawStep {
  ts?: string | number | null;
  label?: string | null;
  detail?: string | null;
  raw_detail?: string | null;
  status?: string | null;
  // tolerated aliases from older/newer server shapes
  name?: string | null;
  event_id?: string | null;
  message?: string | null;
}

export interface RawArtifact {
  artifact_id?: string | null;
  name?: string | null;
  kind?: string | null;
  path?: string | null;
  size_bytes?: number | null;
  byte_size?: number | null;
  sha256?: string | null;
  media_type?: string | null;
  created_at?: number | string | null;
  verified?: boolean | null;
  source_stage?: string | null;
  download_url?: string | null;
}

export interface RawProgress {
  status?: string | null;
  current_event_id?: string | null;
  completed_events?: number | string[] | null;
  elapsed_seconds?: number | null;
}

export interface RawExtra {
  kind?: string | null;
  job_id?: string | null;
  model?: string | null;
  elapsed_seconds?: number | null;
  steps?: Array<RawStep | string> | null;
  artifacts?: RawArtifact[] | null;
  progress?: RawProgress | null;
  attachments?: MessageAttachment[] | null;
  cua?: CuaTraceInfo | null;
}

export type BubbleFlowType = "direct" | "iteration" | "computer_use" | "guard";
export type BubbleStatus = "running" | "done" | "error" | "cancelled";

export interface BubbleStep {
  ts: string;
  label: string;
  detail: string;
  status: string;
  event_id: string;
  kind: string;
  cua?: CuaAction | null;
  [key: string]: unknown;
}

export interface BubbleProgress {
  status: string;
  current_event_id: string;
  completed_events: number;
  phase_label: string;
  [key: string]: unknown;
}

export interface BubbleArtifact {
  artifact_id?: string;
  name: string;
  url: string;
  kind: string;
  size_bytes?: number;
  sha256?: string;
  verified?: boolean;
  source_stage?: string;
  created_at?: number | string | null;
  [key: string]: unknown;
}

export interface BubbleAttachment {
  name: string;
  size: number;
  content_type: string;
  is_image: boolean;
  url: string;
  sha256?: string;
  /** "cua" for screenshots materialised from computer_use actions. */
  source?: string;
  action_id?: string;
  [key: string]: unknown;
}

export interface BubbleImage {
  url: string;
  name: string;
  source: "attachment" | "artifact" | "cua" | string;
  sha256?: string;
  action_id?: string;
  artifact_id?: string;
  [key: string]: unknown;
}

export interface BubbleCua {
  session_id?: string;
  actions: CuaAction[];
  approvals: CuaAction[];
  [key: string]: unknown;
}

// ---- Unified trace (2026-12-17): plan blocks + flow boxes + events ----
// Additive fields on BubbleView; legacy `steps`/`cua` stay for fallback.
export interface BubblePlanBlock {
  at?: string | number | null;
  kind: "entry" | "round" | "route" | string;
  title?: string;
  text?: string;
  steps?: string[];
  flows?: string[];
  route?: string;
  reason?: string;
  goal?: string;
  [key: string]: unknown;
}

export interface BubbleFlowEventDetail {
  headline?: string;
  outcome?: string;
  summary?: string;
  claims?: string[];
  text?: string;
  answer?: string;
  plan?: string[];
  steps?: string[];
  goal?: string;
  route?: string;
  reason?: string;
  next_goals?: string[];
  actions?: CuaAction[];
  cua_session_id?: string;
  artifacts?: unknown[];
  evidence_refs?: unknown[];
  metrics?: unknown;
  output_excerpt?: string;
  [key: string]: unknown;
}

export interface BubbleFlowEvent {
  event_id?: string;
  event_type?: string;
  node_id?: string;
  label?: string;
  status?: string;
  started_at?: string | number | null;
  finished_at?: string | number | null;
  duration_ms?: number | null;
  attempt?: number | null;
  summary?: string;
  error?: string;
  detail?: BubbleFlowEventDetail;
  [key: string]: unknown;
}

export interface BubbleFlow {
  flow_id?: string;
  name?: string;
  flow_type?: string;
  version?: string | number | null;
  label?: string;
  status?: string;
  started_at?: string | number | null;
  finished_at?: string | number | null;
  duration_ms?: number | null;
  planned?: boolean;
  event_count?: number;
  events?: BubbleFlowEvent[];
  [key: string]: unknown;
}

export interface BubbleTracePlanItem {
  type: "plan";
  plan: BubblePlanBlock;
  [key: string]: unknown;
}

export interface BubbleTraceFlowItem {
  type: "flow";
  flow: BubbleFlow;
  [key: string]: unknown;
}

export type BubbleTraceItem = BubbleTracePlanItem | BubbleTraceFlowItem;

// Unified BubbleView returned by GET /api/chat/<conv> at messages[].bubble.
// Frontend components consume ONLY this shape (legacy fields are ignored).
export interface BubbleView {
  schema_version: number;
  message_id: string;
  role: "user" | "assistant";
  flow_type: BubbleFlowType;
  title: string;
  final_text: string;
  text?: string;
  ts: string;
  status: BubbleStatus;
  error: string;
  elapsed: number | null;
  model: string;
  steps: BubbleStep[];
  progress: BubbleProgress;
  artifacts: BubbleArtifact[];
  attachments: BubbleAttachment[];
  images: BubbleImage[];
  cua: BubbleCua | null;
  job_id: string;
  kind: string;
  extra: Record<string, unknown>;
  // Additive unified trace (older payloads omit these; lib/trace.ts rebuilds
  // a legacy flow from `steps`/`cua` when trace/flows are absent).
  trace_version?: number;
  plan?: BubblePlanBlock[];
  flows?: BubbleFlow[];
  trace?: BubbleTraceItem[];
  /** Internal/auxiliary flows: never rendered, never counted in the header. */
  internal_flows?: BubbleFlow[];
}

// Raw message envelope from GET /api/chat/<conv>.  The old compatible fields
// are still returned by the server for rollback, but the UI only reads
// `bubble`; lib/turn.ts deliberately ignores the legacy fields.
export interface RawTurnMessage {
  id?: string | null;
  message_id?: string | null;
  role?: string | null;
  ts?: string | number | null;
  bubble?: BubbleView | null;
}

export interface RawConversation {
  conversation_id: string;
  title?: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  messages?: RawTurnMessage[] | null;
  pending_evolution?: boolean;
}

export interface TurnResult {
  conversation_id: string;
  message_id: string;
  mode?: string;
  job_id?: string;
  status?: string;
  model?: string;
}


// GET /api/evolution — evolution console projection (shared with the panel).
export interface EvolutionEvent {
  seq?: number;
  at?: string;
  event?: string;
  cycle?: number;
  reason?: string;
  [key: string]: unknown;
}

export interface EvolutionDaemon {
  status: string;
  owner_id?: string;
  cycles_completed?: number;
  cycles_today?: number;
  last_cycle_at?: string;
  pause_reason?: string;
  checkpoint?: Record<string, unknown>;
  budget?: { max_cycles_per_day?: number };
  lease_present?: boolean;
}

export interface EvolutionCandidate {
  candidate_id: string;
  kind?: string;
  title?: string;
  status?: string;
  score?: number;
  frequency?: number;
  evidence_strength?: number;
  evidence?: string[];
}

export interface EvolutionApplied {
  candidate_id: string;
  applied?: boolean;
  rolled_back?: boolean;
  production_effective?: boolean;
  reason?: string;
  applied_commit?: string;
  benchmark_ok?: boolean;
  business?: Record<string, unknown>;
}

export interface EvolutionKnowledgeRow {
  id: string;
  title?: string;
  version?: number;
  source?: string;
}

export interface EvolutionActiveLearningRow {
  candidate_id: string;
  status?: string;
  kind?: string;
  title?: string;
}

export interface EvolutionInstruction {
  at?: string;
  instruction?: string;
}

export interface EvolutionRecord {
  when: string;
  outcome: string;
  summary: string;
}

export interface EvolutionInstructionRow {
  when: string;
  text: string;
  status: string;
}

export interface EvolutionQueueRow {
  id?: string;
  at?: string;
  text?: string;
  origin?: string;
}

export interface EvolutionQueueView {
  running?: EvolutionQueueRow | null;
  pending?: EvolutionQueueRow[];
  active_job?: string;
}

export interface EvolutionHistoryRow {
  when: string;
  source: string;
  source_label: string;
  request: string;
  outcome: string;
  summary: string;
  production_effective?: boolean;
}

export interface EvolutionSelfView {
  status: string;
  current: EvolutionRecord | null;
  last: EvolutionRecord | null;
  records: EvolutionRecord[];
  instructions: EvolutionInstructionRow[];
  queue?: EvolutionQueueView;
  history?: EvolutionHistoryRow[];
}

export interface EvolutionSnapshot {
  schema_version?: number;
  generated_at?: string;
  workspace?: string;
  daemon: EvolutionDaemon;
  timeline: EvolutionEvent[];
  cycles: EvolutionEvent[];
  candidates: EvolutionCandidate[];
  candidate_total?: number;
  applied: EvolutionApplied[];
  knowledge: EvolutionKnowledgeRow[];
  active_learning: EvolutionActiveLearningRow[];
  instructions: EvolutionInstruction[];
  actions?: Record<string, { enabled?: boolean }>;
  self_evolution?: EvolutionSelfView;
}

// GET /api/arch — the architecture self-inspection snapshot.  Layers hold the
// six ordered code layers plus budgets, the frozen-contract section pins the
// flow/event registry, and components/flows/tools/counts describe the runtime.
export interface ArchLayers {
  layers: Record<string, number>;
  packages: Record<string, string[]>;
  budgets: Record<string, number>;
  target_layout: Record<string, string>;
}

export interface ArchBaseline {
  kernel_share?: number;
  kernel_upward?: number;
  kernel_upward_deferred?: number;
  kernel_upward_module_level?: number;
  import_time_cycles?: number;
  package_cycles?: number;
  legacy_edges_total?: number;
  violations_total?: number;
  violations?: Record<string, number>;
  [key: string]: unknown;
}

export interface ArchFrozen {
  flow_count: number;
  flows: string[];
  event_count: number;
  flow_registry_version: string;
  event_catalog_version: string;
  allowed_routes: string[];
  web_delivery_channels: string[];
}

export interface ArchComponent {
  name: string;
  kind: string;
  version: string;
  summary: string;
  provides: string[];
}

export interface ArchLayerDef {
  key: string;
  label: string;
  sub: string;
}

export interface ArchBudgetRow {
  key: string;
  label: string;
  value?: number | null;
}

export interface ArchSchema {
  id: string;
  title: string;
  path: string;
}

export interface ImproveSystemInfo {
  protocol_version?: number;
  approved_rules?: string[];
  review?: { items?: number; audit_events?: number; audit_ok?: boolean };
  health?: { ok?: boolean };
  [key: string]: unknown;
}

export interface ArchSnapshot {
  layers: ArchLayers;
  layer_defs?: ArchLayerDef[];
  budget_rows?: ArchBudgetRow[];
  baseline: ArchBaseline;
  frozen: ArchFrozen;
  components: ArchComponent[];
  schemas?: ArchSchema[];
  flows: string[];
  tools: string[];
  counts: { sessions: number; teams: number };
  backend?: BackendInfo;
}

// GET /api/arch/check — one on-demand architecture check run (up to 60s).
export interface ArchCheck {
  ok: boolean;
  returncode: number | null;
  output: string;
  stderr: string;
}

// GET /api/agent/teams — recent agent-team DAG runs and their tasks.
export interface TeamTask {
  task_id: string;
  status: string;
  result?: string | null;
  error?: string | null;
  session_id?: string | null;
  role?: string | null;
  prompt?: string | null;
  depends_on?: string[];
  started_at?: string | null;
  finished_at?: string | null;
}

export interface TeamRecord {
  team_id: string;
  status: string;
  created_at?: string | null;
  finished_at?: string | null;
  model?: string | null;
  max_parallel?: number | null;
  tasks: TeamTask[];
}

export interface TeamList {
  count?: number;
  teams: TeamRecord[];
}

// One pending tool-call approval (POST /api/agent/turn blocks on these while a
// write/execute tool needs a human decision on this page).
export interface ApprovalRecord {
  approval_id: string;
  tool: string;
  call_id?: string | null;
  turn_id?: string | null;
  arguments?: Record<string, unknown>;
  preview?: string;
  created_at: number;
  expires_at: number;
  timeout_seconds?: number;
  status: "pending" | "approved" | "denied" | "expired" | string;
  decided_at?: number | null;
}

export interface ApprovalList {
  approvals: ApprovalRecord[];
  server_time: number;
}

// Computer Use (CUA) bridge approvals/actions/events.
export interface CuaAction {
  action_id: string;
  app: string;
  action: string;
  session_id?: string;
  params_summary?: Record<string, unknown>;
  model_fingerprint?: string;
  status: string;
  decision?: string;
  reason?: string;
  created_at?: number;
  expires_at?: number;
  decided_at?: number | null;
  decided_by?: string;
  finished_at?: number | null;
  elapsed_ms?: number;
  result?: string;
  error?: string;
  screenshot?: { path?: string; sha256?: string; width?: number; height?: number; url?: string } | null;
  screenshot_sha256?: string;
  screenshot_url?: string;
  [key: string]: unknown;
}

export interface CuaApprovalList {
  approvals: CuaAction[];
  server_time: number;
}

export interface CuaActionList {
  actions: CuaAction[];
}

export interface CuaEvent {
  ts?: number;
  event?: string;
  action_id?: string;
  app?: string;
  action?: string;
  status?: string;
  error?: string;
  result?: string;
}

export interface CuaEventList {
  events: CuaEvent[];
}

export interface CuaStatus {
  enabled: boolean;
  allowed_apps?: string[];
  allowed_actions?: string[];
  pending_approvals?: number;
  bridge?: { bridge_id?: string; connected?: boolean; apps?: string[]; platform?: string } | null;
}

// A user-uploaded file attached to a bubble (images render inline).
export interface MessageAttachment {
  name: string;
  size?: number;
  content_type?: string;
  is_image?: boolean;
  url: string;
}

// Per-bubble computer-use trace stored on the assistant message.
export interface CuaTraceInfo {
  session_id?: string;
  actions?: CuaAction[];
}

export interface WorkResult {
  job_id: string;
  status: string;
  title?: string;
  request?: string;
  error?: string;
  current_event_id?: string;
  elapsed_seconds?: number;
  summary?: string;
  artifacts?: RawArtifact[];
}

// Task-graph panel (task graph step 7): the same durable graphs the scheduler writes.
export interface TaskGraphRow {
  root_job_id: string;
  graph_id: string;
  rollup: string;
  task_count: number;
  by_status: Record<string, number>;
  priority?: number;
  updated_at?: string | number | null;
}

export interface TaskRow {
  task_id: string;
  kind: string;
  title: string;
  status: string;
  depends_on: string[];
  attempts: number;
  error: string;
  lease_owner?: string;
  updated_at?: string | number | null;
  output?: Record<string, unknown>;
  evidence?: Record<string, unknown>;
}

export interface TaskGraphList {
  graphs: TaskGraphRow[];
  error?: string;
}

export interface TaskGraphDetail {
  schema_version: number;
  graph: TaskGraphRow;
  tasks: TaskRow[];
}

async function request<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const isForm = typeof FormData !== "undefined" && init.body instanceof FormData;
  const send = (extra: Record<string, string> = {}): Promise<Response> => {
    // A hung connection (tunnel blip / laptop sleep) must not wedge the polling
    // loops: abort after 25s so the next tick retries instead of waiting forever.
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = controller ? window.setTimeout(() => controller.abort(), 25000) : null;
    return fetch(path, {
      credentials: "include",
      ...init,
      signal: init.signal || (controller ? controller.signal : undefined),
      headers: isForm
        ? { ...(init.headers || {}), ...extra }
        : { "Content-Type": "application/json", ...(init.headers || {}), ...extra },
    })
      .catch((err) => {
        if (controller && controller.signal.aborted && !init.signal) {
          throw new Error("请求超时（25 秒）：服务暂时不可达，稍后自动重试");
        }
        throw err;
      })
      .finally(() => {
        if (timer !== null) window.clearTimeout(timer);
      });
  };
  let response = await send();
  // A core restart or an expired cookie invalidates the web session; a POST then
  // fails with 403.  Refresh /api/session once and retry instead of surfacing a
  // confusing "发送失败" to the user.
  const method = String(init.method || "GET").toUpperCase();
  if (response.status === 403 && method !== "GET") {
    try {
      const session = (await fetch("/api/session", { credentials: "include" }).then((r) => r.json())) as {
        csrf_token?: string;
      };
      if (session && session.csrf_token) {
        response = await send({ "X-CSRF": session.csrf_token });
      }
    } catch {
      /* keep the original 403 response */
    }
  }
  if (!response.ok) {
    let message = response.statusText;
    try {
      const body = (await response.json()) as { error?: string };
      if (body && body.error) message = body.error;
    } catch {
      /* keep statusText */
    }
    throw new Error(`HTTP ${response.status}: ${message}`);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  healthz(): Promise<{ ok: boolean }> {
    return request("/healthz");
  },
  session(): Promise<SessionInfo> {
    return request("/api/session");
  },
  login(token: string): Promise<SessionInfo> {
    return request("/login", { method: "POST", body: JSON.stringify({ token }) });
  },
  listConversations(offset = 0, limit = 50): Promise<ConversationPage> {
    const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    return request(`/api/conversations?${query.toString()}`);
  },
  models(): Promise<ModelCatalog> {
    return request("/api/models");
  },
  // API 设置：读取时不含密钥；保存时 api_key 省略/留空表示保留原值。
  apiConfig(): Promise<ApiConfigState> {
    return request("/api/config/api");
  },
  saveApiConfig(payload: ApiConfigPayload, csrf: string): Promise<ApiConfigState> {
    return request("/api/config/api", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(payload),
    });
  },
  // 设置界面：安装与位置概览、打开文件夹、远程扩展（服务器连接）。
  settingsOverview(): Promise<SettingsOverview> {
    return request("/api/settings/overview");
  },
  openSettingsFolder(
    target: "workspace" | "conversations" | "install" | "desktop_home",
    csrf: string,
  ): Promise<{ ok: boolean; opened?: boolean; path?: string; error?: string }> {
    return request("/api/settings/open-folder", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ target }),
    });
  },
  remoteStatus(): Promise<{ ok?: boolean; remote?: RemoteStatus }> {
    return request("/api/desktop/remote/status");
  },
  remoteConnect(
    payload: { base_url: string; token: string; label?: string },
    csrf: string,
  ): Promise<{ ok?: boolean; remote?: RemoteStatus; error?: string }> {
    return request("/api/desktop/remote/connect", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(payload),
    });
  },
  remoteDisconnect(csrf: string): Promise<{ ok?: boolean; remote?: RemoteStatus }> {
    return request("/api/desktop/remote/disconnect", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({}),
    });
  },
  postTurn(
    body: {
      message: string;
      conversation_id?: string;
      model?: string;
      files?: File[];
      cua_approval_mode?: "manual" | "auto";
    },
    csrf: string,
  ): Promise<TurnResult> {
    const files = body.files || [];
    if (files.length > 0) {
      const form = new FormData();
      form.append("message", body.message);
      if (body.conversation_id) form.append("conversation_id", body.conversation_id);
      if (body.model) form.append("model", body.model);
      if (body.cua_approval_mode) form.append("cua_approval_mode", body.cua_approval_mode);
      files.forEach((file) => form.append("files", file));
      return request("/api/turn", {
        method: "POST",
        headers: { "X-CSRF": csrf },
        body: form,
      });
    }
    const { files: _files, ...jsonBody } = body;
    return request("/api/turn", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(jsonBody),
    });
  },
  getConversation(conversationId: string): Promise<RawConversation> {
    return request("/api/chat/" + encodeURIComponent(conversationId));
  },
  renameConversation(
    conversationId: string,
    title: string,
    csrf: string,
  ): Promise<{ conversation_id: string; title: string }> {
    return request("/api/conversations/" + encodeURIComponent(conversationId), {
      method: "PATCH",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ title }),
    });
  },
  // Fallback for a bubble stuck on running while its job is already terminal
  // (e.g. the in-process monitor thread died with a server restart).
  finalizeTurn(
    conversationId: string,
    messageId: string,
    csrf: string,
  ): Promise<{ status: string }> {
    return request("/api/turn/finalize", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ conversation_id: conversationId, message_id: messageId }),
    });
  },
  workResult(jobId: string): Promise<WorkResult> {
    return request("/api/work/" + encodeURIComponent(jobId) + "/result");
  },
  // Pending tool-call approvals; GET frequency is driven by pages/Chat.tsx.
  listApprovals(): Promise<ApprovalList> {
    return request("/api/agent/approvals");
  },
  approval(approvalId: string): Promise<ApprovalRecord> {
    return request("/api/agent/approvals/" + encodeURIComponent(approvalId));
  },
  decideApproval(
    approvalId: string,
    allow: boolean,
    csrf: string,
  ): Promise<ApprovalRecord> {
    return request("/api/agent/approvals/" + encodeURIComponent(approvalId), {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ allow }),
    });
  },
  // Computer Use: status, approvals, actions and audit events.
  cuaStatus(): Promise<CuaStatus> {
    return request("/api/cua/status");
  },
  cuaApprovals(): Promise<CuaApprovalList> {
    return request("/api/cua/approvals");
  },
  decideCuaApproval(
    actionId: string,
    allow: boolean,
    reason: string,
    csrf: string,
  ): Promise<CuaAction> {
    return request("/api/cua/approvals/" + encodeURIComponent(actionId), {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ allow, reason }),
    });
  },
  cuaActions(limit = 10): Promise<CuaActionList> {
    return request("/api/cua/actions?limit=" + encodeURIComponent(String(limit)));
  },
  cuaEvents(limit = 20): Promise<CuaEventList> {
    return request("/api/cua/events?limit=" + encodeURIComponent(String(limit)));
  },
  cuaScreenshotUrl(actionId: string, version = ""): string {
    const suffix = version ? `?t=${encodeURIComponent(version)}` : "";
    return "/api/cua/actions/" + encodeURIComponent(actionId) + "/screenshot" + suffix;
  },
  // Evolution console: snapshot + timeline + explicit local actions.
  evolution(): Promise<EvolutionSnapshot> {
    return request("/api/evolution");
  },
  evolutionEvents(sinceSeq = 0, limit = 100): Promise<{ events: EvolutionEvent[]; next_since?: number }> {
    return request(
      "/api/evolution/events?since_seq=" +
        encodeURIComponent(String(sinceSeq)) +
        "&limit=" +
        encodeURIComponent(String(limit)),
    );
  },
  evolutionAction(
    action: string,
    payload: Record<string, unknown>,
    csrf: string,
  ): Promise<Record<string, unknown>> {
    return request("/api/evolution/actions", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ action, ...payload }),
    });
  },
  // Lightweight improve/system header info (protocol version, counts).
  improveSystem(): Promise<ImproveSystemInfo> {
    return request("/api/improve/system");
  },
  // System panel: architecture snapshot, on-demand check, recent teams.
  arch(): Promise<ArchSnapshot> {
    return request("/api/arch");
  },
  archCheck(): Promise<ArchCheck> {
    return request("/api/arch/check");
  },
  teams(limit = 20): Promise<TeamList> {
    return request("/api/agent/teams?limit=" + encodeURIComponent(String(limit)));
  },
  // Task graphs (durable scheduler state); read-only views for the panel.
  tasks(limit = 20): Promise<TaskGraphList> {
    return request("/api/tasks?limit=" + encodeURIComponent(String(limit)));
  },
  taskGraph(rootJobId: string): Promise<TaskGraphDetail> {
    return request("/api/tasks/" + encodeURIComponent(rootJobId));
  },
};
