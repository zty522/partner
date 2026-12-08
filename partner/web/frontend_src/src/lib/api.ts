// Real client to partner/web/api.py.  Every call surfaces actual
// backend failures; no mock data.

export interface Subject {
  subject_id: string;
  display_name: string;
  allowed_instances: string[];
}

export interface Project {
  project_id: string;
  status: string;
  owner_instance: string;
  summary: string;
}

export interface Job {
  job_id: string;
  project_id: string;
  status: string;
  assigned_instance: string;
  persona_hint: string;
  request: string;
  flow_type: string;
  flow_id: string | null;
  error: string | null;
  priority: number;
  // Fields exposed by /api/jobs (list) and /api/jobs/<id>; the old pages
  // never relied on them, the new console shows progress from them.
  mode?: string;
  title?: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  current_event_id?: string | null;
  origin_instance?: string | null;
  // request_fingerprint / intent_contract_json / metadata_json /
  // attachments_json are intentionally NOT exposed by the API.
}

// One entry of /api/jobs/<id>/timeline (events and history share the shape).
export interface JobTimelineEvent {
  actor?: string;
  at?: number | string | null;
  detail?: Record<string, unknown>;
  kind?: string;
  seq?: number;
  from_status?: string | null;
  to_status?: string | null;
  job_id?: string;
}

export interface JobTimeline {
  job_id: string;
  current_status: string;
  events?: JobTimelineEvent[];
  history?: JobTimelineEvent[];
}

export interface TraceEvent {
  sequence: number;
  at: string;
  phase: string;
  flow_id: string;
  flow_type: string;
  node_id: string;
  event_id: string;
  event_type: string;
  attempt: number;
  status: string;
  duration_ms?: number;
  summary?: string;
  has_input: boolean;
  has_output: boolean;
}

export interface TraceFlow {
  flow_id: string;
  flow_type: string;
  version: string;
  description: string;
  status: string;
  nodes: Array<{ node_id: string; event_type: string; depends_on: string[]; runtime_status: string }>;
}

export interface RunTrace {
  job_id: string;
  available: boolean;
  message: string;
  intent_contract: Record<string, unknown>;
  flows: TraceFlow[];
  graph: { schema_version: number; source_job_id: string; flows: unknown[]; nodes: unknown[];
    edges: unknown[]; counts: Record<string, number> };
  events: TraceEvent[];
  stages: Array<{
    name: string; description: string; status: string; event_count: number;
    failed_count: number; summary: string; flow_ids: string[]; event_ids: string[];
  }>;
  user_updates: Array<{ at: string; phase: string; message: string; source_node: string; flow_name: string }>;
  recent_event_updates: Array<{ at: string; phase: string; message: string; source_node: string; flow_name: string }>;
  user_update_count: number;
  milestone_update_count: number;
  outcome: {
    headline: string;
    project: Record<string, any>;
    learning: Record<string, any>;
    evolution: Record<string, any>;
    delivery: Record<string, boolean>;
    report: Record<string, any>;
  };
  acceptance: {
    status: string; score: number; passed: number; required: number;
    failed_check_ids: string[]; interpretation: string;
    checks: Array<{ id: string; label: string; status: string; required: boolean;
      actual: unknown; expected: string; evidence: string }>;
  };
  counts: Record<string, number>;
  completion: {
    recorded: boolean; status: string; error: string; flow_id: string;
    flow_type: string; at: string; completed_nodes: number;
    failed_nodes: number; skipped_nodes: number; final_outputs: Record<string, unknown>;
    recovered: boolean; previous_status: string; previous_error: string; recovery_count: number;
  };
  chains: Record<string, {
    name: string; events: number; completed: number; failed: number;
    delta_event_ids: string[]; last_event_id: string; last_node_id: string;
    last_summary: string;
  }>;
  next_after: number;
  has_more: boolean;
  total_visible_events: number;
  event_view: string;
}

export interface EvolutionRun {
  run_id: string;
  protocol_id: string;
  parent_run_id: string | null;
  code_sha: string;
  code_dirty: boolean;
  model: string;
  state: string;
  score_count: number;
  issue_count: number;
  fixture: string;
}

export interface Artifact {
  artifact_id: string;
  job_id: string;
  type: string;
  kind?: string;
  purpose?: string;
  path: string;
  size_bytes: number;
  byte_size?: number;
  sha256: string;
  produced_at: string | number;
  created_at?: number | string;
  media_type?: string;
  download_url: string;
  preview_url: string;
  previewable: boolean;
}

export interface ConfigView {
  mode: string;
  instances: Array<{
    instance_id: string;
    project_id: string;
    persona_hint: string;
    bot_id: string;
    bot_name: string;
  }>;
  model: string;
  budget: Record<string, unknown>;
  workspace?: string;
}

export interface ExternalSource {
  id: string;
  title: string;
  url: string;
  version_reference: string;
  licence: string;
  status: string;
  reused_in: string;
}

export interface SubmitResult {
  status: string;
  accepted: boolean;
  queued: boolean;
  job_id: string | null;
  assigned_instance: string | null;
  flow_id: string | null;
  web_view_url: string | null;
  delivery: { web: string };
  request_id: string;
  error?: string;
}

// Chat surface (chat-first home page).  The server may return ts as an ISO
// string or an epoch number, so it is typed loosely and normalised in the UI.
export interface ChatMessage {
  role: string;
  text: string;
  ts?: string | number | null;
  status?: string | null;
}

export interface ConversationSummary {
  conversation_id: string;
  title: string;
  updated_at?: string | number | null;
  last_message: string;
}

export interface ChatTurnResult {
  conversation_id: string;
  message_id: string;
  status: string;
}

export interface JobMessage {
  role: string;
  text: string;
}

// --- Auto-routed turn surface (/api/turn + /api/chat/<conv>) ---------------
// One message in, either a direct answer or a bounded work job.  The same
// conversation endpoint is the only polling entry point for both.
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

export interface TurnArtifactRef {
  artifact_id: string;
  name: string;
  kind?: string;
  path?: string;
  size_bytes?: number;
  download_url: string;
}

export interface TurnProgress {
  status?: string;
  current_event_id?: string | null;
  elapsed_seconds?: number | null;
}

export interface TurnMessage {
  message_id: string;
  role: string;
  text: string;
  ts?: string | number | null;
  status?: string | null;
  // Present only on work bubbles.
  kind?: string | null;
  job_id?: string | null;
  artifacts?: TurnArtifactRef[] | null;
  progress?: TurnProgress | null;
}

export interface TurnConversation {
  conversation_id: string;
  title?: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  messages: TurnMessage[];
}

export interface TurnResult {
  conversation_id: string;
  message_id: string;
  status: string;
  model?: string;
}

export interface WorkResultArtifact {
  artifact_id: string;
  name: string;
  kind?: string;
  path?: string;
  size_bytes?: number;
  download_url: string;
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
  artifacts: WorkResultArtifact[];
}

async function request<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await fetch(path, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
  });
  if (!resp.ok) {
    let msg = resp.statusText;
    try { msg = (await resp.json()).error || msg; } catch { /* keep statusText */ }
    throw new Error(`HTTP ${resp.status}: ${msg}`);
  }
  return resp.json();
}

export const api = {
  async healthz(): Promise<{ ok: boolean; workspace?: string }> {
    return request("/healthz");
  },
  async session() {
    return request("/api/session");
  },
  async login(token: string) {
    return request("/login", { method: "POST", body: JSON.stringify({ token }) });
  },
  async logout(csrf: string) {
    return request("/logout", { method: "POST", headers: { "X-CSRF": csrf } });
  },
  async listProjects(): Promise<{ projects: Project[] }> {
    return request("/api/projects");
  },
  async listJobs(opts: { project_id?: string; instance_id?: string; limit?: number }): Promise<{ jobs: Job[] }> {
    const qs = new URLSearchParams();
    if (opts.project_id) qs.set("project_id", opts.project_id);
    if (opts.instance_id) qs.set("instance_id", opts.instance_id);
    if (opts.limit) qs.set("limit", String(opts.limit));
    return request("/api/jobs?" + qs.toString());
  },
  async getJob(job_id: string): Promise<Job> {
    // Older backend routes wrap the record as {"job": ...}; newer socket
    // routes may return the record directly.  Accept both.
    const value = await request<{ job?: Job }>("/api/jobs/" + encodeURIComponent(job_id));
    return (value.job ?? (value as unknown as Job));
  },
  async jobMessages(job_id: string): Promise<{ messages: JobMessage[] }> {
    return request("/api/jobs/" + encodeURIComponent(job_id) + "/messages");
  },
  async jobTimeline(job_id: string): Promise<JobTimeline> {
    return request("/api/jobs/" + encodeURIComponent(job_id) + "/timeline");
  },
  async runTrace(job_id: string, opts: { after?: number; limit?: number; view?: "business" | "all" } = {}): Promise<RunTrace> {
    const qs = new URLSearchParams();
    qs.set("limit", String(opts.limit || 120));
    qs.set("after", String(opts.after || 0));
    qs.set("view", opts.view || "business");
    return request("/api/jobs/" + job_id + "/run-trace?" + qs.toString());
  },
  async traceEvent(job_id: string, event_id: string): Promise<{ lifecycle: any[] }> {
    return request("/api/jobs/" + job_id + "/run-trace/events/" + encodeURIComponent(event_id));
  },
  async submit(body: {
    instance?: string;
    request_id: string;
    message: string;
    project_id?: string;
    mode?: string;
    scope?: string;
    report_policy?: string;
    execution_constraints?: Record<string, unknown>;
  }, csrf: string): Promise<SubmitResult> {
    return request("/api/submit", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(body),
    });
  },
  async cancel(job_id: string, csrf: string) {
    return request("/api/cancel/" + job_id, {
      method: "POST",
      headers: { "X-CSRF": csrf },
    });
  },
  async capabilityMatrix() {
    return request("/api/capability_matrix");
  },
  async evolutionRuns(opts: { protocol_id?: string; project_id?: string; limit?: number } = {}): Promise<{ runs: EvolutionRun[] }> {
    const qs = new URLSearchParams();
    if (opts.protocol_id) qs.set("protocol_id", opts.protocol_id);
    if (opts.project_id) qs.set("project_id", opts.project_id);
    if (opts.limit) qs.set("limit", String(opts.limit));
    return request("/api/evolution/runs?" + qs.toString());
  },
  async evolutionCompare(run_id: string): Promise<{ comparison: any }> {
    return request("/api/evolution/" + run_id + "/compare");
  },
  async listArtifacts(opts: { job_id?: string; type?: string; limit?: number } = {}): Promise<{ artifacts: Artifact[] }> {
    const qs = new URLSearchParams();
    if (opts.job_id) qs.set("job_id", opts.job_id);
    if (opts.type) qs.set("type", opts.type);
    if (opts.limit) qs.set("limit", String(opts.limit));
    return request("/api/artifacts?" + qs.toString());
  },
  async externalSources(): Promise<{ sources: ExternalSource[] }> {
    return request("/api/learning/sources");
  },
  async config(): Promise<ConfigView> {
    return request("/api/config");
  },
  // --- Chat-first home page -------------------------------------------------
  async listConversations(): Promise<{ conversations: ConversationSummary[] }> {
    return request("/api/conversations");
  },
  async sendChat(body: { message: string; conversation_id: string }, csrf: string): Promise<ChatTurnResult> {
    return request("/api/chat", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(body),
    });
  },
  async getChat(conversation_id: string): Promise<{ conversation_id: string; messages: ChatMessage[] }> {
    return request("/api/chat/" + encodeURIComponent(conversation_id));
  },
  // --- Auto-routed turn surface --------------------------------------------
  async models(): Promise<ModelCatalog> {
    return request("/api/models");
  },
  async postTurn(
    body: { message: string; conversation_id?: string; model?: string },
    csrf: string,
  ): Promise<TurnResult> {
    return request("/api/turn", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(body),
    });
  },
  async getTurnConversation(conversation_id: string): Promise<TurnConversation> {
    return request("/api/chat/" + encodeURIComponent(conversation_id));
  },
  // Fallback finalize for a bubble that is stuck on running while its job is
  // already terminal (e.g. the in-process monitor thread died with a restart).
  async finalizeTurn(
    conversation_id: string,
    message_id: string,
    csrf: string,
  ): Promise<{ status: string; message?: TurnMessage }> {
    return request("/api/turn/finalize", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify({ conversation_id, message_id }),
    });
  },
  async workResult(job_id: string): Promise<WorkResult> {
    return request("/api/work/" + encodeURIComponent(job_id) + "/result");
  },
};
