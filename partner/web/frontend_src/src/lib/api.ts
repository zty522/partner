// Minimal client for partner/web.  Every call surfaces real backend failures;
// there is no mock data in this file.

export interface Subject {
  subject_id: string;
  display_name: string;
  allowed_instances?: string[];
}

export interface SessionInfo {
  csrf_token: string;
  subject: Subject;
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

export interface ConversationSummary {
  conversation_id: string;
  title: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  last_message?: string | null;
}

export interface RawStep {
  ts?: string | number | null;
  label?: string | null;
  detail?: string | null;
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
}

// One bubble from GET /api/chat/<conv>.  The server may expose the work payload
// either nested under `extra` (documented contract) or flattened on the message
// (current backend); lib/turn.ts accepts both.
export interface RawTurnMessage {
  id?: string | null;
  message_id?: string | null;
  role?: string | null;
  text?: string | null;
  ts?: string | number | null;
  status?: string | null;
  kind?: string | null;
  job_id?: string | null;
  model?: string | null;
  elapsed_seconds?: number | null;
  steps?: Array<RawStep | string> | null;
  artifacts?: RawArtifact[] | null;
  progress?: RawProgress | null;
  extra?: RawExtra | null;
}

export interface RawConversation {
  conversation_id: string;
  title?: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
  messages?: RawTurnMessage[] | null;
}

export interface TurnResult {
  conversation_id: string;
  message_id: string;
  mode?: string;
  job_id?: string;
  status?: string;
  model?: string;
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

async function request<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
  });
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
  listConversations(): Promise<{ conversations: ConversationSummary[] }> {
    return request("/api/conversations");
  },
  models(): Promise<ModelCatalog> {
    return request("/api/models");
  },
  postTurn(
    body: { message: string; conversation_id?: string; model?: string },
    csrf: string,
  ): Promise<TurnResult> {
    return request("/api/turn", {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: JSON.stringify(body),
    });
  },
  getConversation(conversationId: string): Promise<RawConversation> {
    return request("/api/chat/" + encodeURIComponent(conversationId));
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
};
