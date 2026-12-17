// Subagent HUD timeline (P3, 2026-12-17).
//
// One line/branch per native subagent, grouped under its parent line, with:
//   - states: 开始 / 运行中 / 等待 / 审批中 / 完成 / 失败 / 取消 (+ interrupted/rejected);
//   - parent line showing whether the parent is still working (继续工作中) or idle;
//   - waiting minutes for approval/paused children;
//   - red-X "连接断开" when the HUD poll/SSE is disconnected (or a row is);
//   - click on a node jumps to the child's session/message (onSelect);
//   - parent/user actions wired via props: allow / reject (with feedback) /
//     interrupt / cancel. High-risk results are marked 需人工审批 and send
//     actor="human"; normal completion approvals send actor="parent".
//
// The component is self-contained (no edits to lib/api.ts or styles.css):
// inline styles keep it readable if the root does not add CSS; class names
// (`subagent-timeline`, `subagent-row`, `subagent-approval`, ...) are provided
// for the shell stylesheet to override.

import { useMemo, useState } from "react";

export type SubagentStatus =
  | "queued"
  | "running"
  | "waiting"
  | "waiting_parent_approval"
  | "approved"
  | "rejected"
  | "interrupted"
  | "cancelled"
  | "failed"
  | "done";

export interface SubagentRow {
  id?: string;
  name: string;
  parent?: string;
  root?: string;
  depth?: number;
  title?: string;
  status: SubagentStatus | string;
  parent_session_id?: string;
  parent_agent?: string;
  child_session_id?: string;
  session_id?: string;
  requires_human?: boolean;
  approval_id?: string;
  approval_status?: string;
  result_preview?: string;
  error?: string;
  wait_seconds?: number;
  wait_minutes?: number;
  elapsed_seconds?: number;
  waiting_since?: number | null;
  disconnected?: boolean;
  connection_state?: string;
  attempt?: number;
}

export interface SubagentApproval {
  approval_id: string;
  subagent_id?: string;
  agent_name?: string;
  agent_title?: string;
  child_session_id?: string;
  kind?: string;
  status?: string;
  requires_human?: boolean;
  reason?: string;
  result_preview?: string;
  feedback?: string;
  created_at?: number;
  waiting_since?: number;
  wait_seconds?: number;
  wait_minutes?: number;
}

export interface SubagentParentLine {
  name: string;
  working?: boolean;
  active_children?: number;
  waiting_approval?: number;
}

export interface SubagentDecisionOptions {
  actor: "parent" | "human";
  reason?: string;
  feedback?: string;
}

export interface SubagentTimelineProps {
  subagents: SubagentRow[];
  /** Pending approval queue (GET /api/subagents/approvals). */
  approvals?: SubagentApproval[];
  /** Optional parent aggregation from GET /api/subagents (`parents`). */
  parents?: SubagentParentLine[];
  /** Server timestamp (epoch seconds) of the snapshot; used as "now" when nowMs is absent. */
  serverTime?: number;
  /** Client clock override for deterministic tests (epoch ms). */
  nowMs?: number;
  /** True when the HUD poll/SSE connection is down -> red X + 连接断开. */
  disconnected?: boolean;
  /** Force the parent line to "继续工作中" even if no child is currently active. */
  parentWorking?: boolean;
  /** approval_id -> true while a decision request is in flight. */
  deciding?: Record<string, boolean>;
  onApprove: (approvalId: string, options: SubagentDecisionOptions) => void;
  onReject: (approvalId: string, options: SubagentDecisionOptions) => void;
  onInterrupt: (agentName: string) => void;
  onCancel: (agentName: string) => void;
  /** Click a node -> jump to the child session/message. */
  onSelect?: (row: SubagentRow) => void;
}

const ACTIVE_STATES = new Set(["queued", "running", "waiting"]);

const STATUS_LABELS: Record<string, string> = {
  queued: "开始",
  running: "运行中",
  waiting: "等待",
  waiting_parent_approval: "审批中",
  approved: "完成",
  done: "完成",
  rejected: "已拒绝",
  interrupted: "已中断",
  cancelled: "取消",
  failed: "失败",
};

const STATUS_COLORS: Record<string, string> = {
  queued: "#6b7280",
  running: "#2563eb",
  waiting: "#b45309",
  waiting_parent_approval: "#b45309",
  approved: "#15803d",
  done: "#15803d",
  rejected: "#b91c1c",
  failed: "#b91c1c",
  cancelled: "#6b7280",
  interrupted: "#6b7280",
};

const STATUS_DOTS: Record<string, string> = {
  queued: "○",
  running: "●",
  waiting: "◐",
  waiting_parent_approval: "⏳",
  approved: "✓",
  done: "✓",
  rejected: "✕",
  failed: "✕",
  cancelled: "⊘",
  interrupted: "⊘",
};

/** "等待 N 分钟" from seconds; sub-minute waits read "等待 <1 分钟". */
export function formatWaitMinutes(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "等待 <1 分钟";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return "等待 <1 分钟";
  return `等待 ${minutes} 分钟`;
}

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status || "未知";
}

function isActiveStatus(status: string): boolean {
  return ACTIVE_STATES.has(status);
}

function resolveWaitSeconds(
  row: SubagentRow,
  approval: SubagentApproval | undefined,
  nowSec: number,
): number {
  if (typeof row.waiting_since === "number" && row.waiting_since > 0) {
    return Math.max(0, nowSec - row.waiting_since);
  }
  if (typeof row.wait_seconds === "number" && row.wait_seconds > 0) {
    return row.wait_seconds;
  }
  if (approval) {
    if (typeof approval.waiting_since === "number" && approval.waiting_since > 0) {
      return Math.max(0, nowSec - approval.waiting_since);
    }
    if (typeof approval.created_at === "number" && approval.created_at > 0) {
      return Math.max(0, nowSec - approval.created_at);
    }
    if (typeof approval.wait_seconds === "number" && approval.wait_seconds > 0) {
      return approval.wait_seconds;
    }
  }
  return 0;
}

function parentOf(row: SubagentRow): string {
  if (row.parent) return row.parent;
  if (row.name.includes("/")) return row.name.slice(0, row.name.lastIndexOf("/"));
  return "parent";
}

function depthOf(row: SubagentRow, parent: string): number {
  if (typeof row.depth === "number") return row.depth;
  return row.name.split("/").length - 1 || (parent.includes("/") ? 1 : 0);
}

function findPendingApproval(
  row: SubagentRow,
  approvals: SubagentApproval[],
): SubagentApproval | undefined {
  return approvals.find(
    (item) =>
      (item.status || "pending") === "pending" &&
      ((row.approval_id && item.approval_id === row.approval_id) ||
        (item.agent_name && item.agent_name === row.name)),
  );
}

const S = {
  root: {
    border: "1px solid #e5e7eb",
    borderRadius: 10,
    background: "#fbfcfe",
    padding: "10px 12px",
    fontSize: 13,
    color: "#1f2937",
    marginBottom: 8,
  } as const,
  header: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap" as const,
    marginBottom: 6,
    fontWeight: 600,
  } as const,
  muted: { color: "#6b7280", fontWeight: 400 } as const,
  parentLine: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    padding: "4px 0",
    fontWeight: 600,
  } as const,
  row: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap" as const,
    padding: "5px 0 5px 10px",
    borderLeft: "2px solid #e5e7eb",
    marginLeft: 4,
  } as const,
  node: {
    display: "inline-flex",
    alignItems: "center",
    gap: 6,
    border: "none",
    background: "transparent",
    padding: 0,
    cursor: "pointer",
    color: "#1d4ed8",
    fontWeight: 500,
    fontSize: 13,
  } as const,
  badge: {
    display: "inline-flex",
    alignItems: "center",
    gap: 4,
    borderRadius: 999,
    padding: "1px 8px",
    fontSize: 12,
    border: "1px solid currentColor",
    whiteSpace: "nowrap" as const,
  } as const,
  button: {
    border: "1px solid #d1d5db",
    borderRadius: 6,
    background: "#fff",
    padding: "2px 8px",
    fontSize: 12,
    cursor: "pointer",
  } as const,
  primary: {
    border: "1px solid #15803d",
    borderRadius: 6,
    background: "#15803d",
    color: "#fff",
    padding: "2px 8px",
    fontSize: 12,
    cursor: "pointer",
  } as const,
  danger: {
    border: "1px solid #b91c1c",
    borderRadius: 6,
    background: "#fff",
    color: "#b91c1c",
    padding: "2px 8px",
    fontSize: 12,
    cursor: "pointer",
  } as const,
  card: {
    margin: "4px 0 8px 18px",
    border: "1px solid #f59e0b",
    borderRadius: 8,
    background: "#fffbeb",
    padding: "8px 10px",
    display: "flex",
    flexDirection: "column" as const,
    gap: 6,
  } as const,
  humanCard: { borderColor: "#b91c1c", background: "#fef2f2" } as const,
  preview: {
    whiteSpace: "pre-wrap" as const,
    wordBreak: "break-word" as const,
    color: "#374151",
    background: "#fff",
    border: "1px solid #f3f4f6",
    borderRadius: 6,
    padding: "4px 6px",
    maxHeight: 96,
    overflow: "auto",
  } as const,
  feedback: {
    width: "100%",
    minHeight: 30,
    borderRadius: 6,
    border: "1px solid #d1d5db",
    padding: "4px 6px",
    fontSize: 12,
    boxSizing: "border-box" as const,
  } as const,
  disconnected: { color: "#d93025", fontWeight: 600 } as const,
};

function RedX({ testId = "subagent-disconnected", label = "连接断开" }: { testId?: string; label?: string }) {
  return (
    <span
      data-testid={testId}
      role="img"
      aria-label={label}
      title={label}
      style={{ ...S.disconnected, fontWeight: 700 }}
    >
      ✕
    </span>
  );
}

function ApprovalCard({
  approval,
  row,
  nowSec,
  busy,
  onApprove,
  onReject,
}: {
  approval: SubagentApproval;
  row?: SubagentRow;
  nowSec: number;
  busy: boolean;
  onApprove: SubagentTimelineProps["onApprove"];
  onReject: SubagentTimelineProps["onReject"];
}) {
  const [feedback, setFeedback] = useState("");
  const requiresHuman = Boolean(approval.requires_human || row?.requires_human);
  const actor: "parent" | "human" = requiresHuman ? "human" : "parent";
  const wait = formatWaitMinutes(resolveWaitSeconds(row || ({ name: approval.agent_name || "" } as SubagentRow), approval, nowSec));
  const preview = approval.result_preview || row?.result_preview || "";
  return (
    <div
      className={"subagent-approval" + (requiresHuman ? " subagent-approval-human" : "")}
      data-testid="subagent-approval"
      data-approval-id={approval.approval_id}
      data-requires-human={requiresHuman ? "1" : "0"}
      style={{ ...S.card, ...(requiresHuman ? S.humanCard : {}) }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <strong>待父代理审批</strong>
        {requiresHuman ? (
          <span data-testid="subagent-human-badge" style={{ ...S.badge, color: "#b91c1c" }}>
            需人工审批
          </span>
        ) : null}
        {approval.kind === "high_risk" ? (
          <span style={{ ...S.badge, color: "#b91c1c" }}>高风险</span>
        ) : null}
        <span data-testid="subagent-wait" style={S.muted}>{wait}</span>
        {approval.reason ? <span style={S.muted}>{approval.reason}</span> : null}
      </div>
      {preview ? (
        <div className="subagent-result-preview" data-testid="subagent-approval-preview" style={S.preview}>
          {preview}
        </div>
      ) : null}
      {requiresHuman ? (
        <div data-testid="subagent-human-hint" style={{ color: "#b91c1c", fontSize: 12 }}>
          高风险结果不能由父代理自行批准，必须由你人工确认。
        </div>
      ) : null}
      <textarea
        className="subagent-feedback"
        data-testid="subagent-feedback"
        data-approval-id={approval.approval_id}
        placeholder="拒绝理由/反馈（可留空；填写后可作为反馈让子 agent 继续）"
        value={feedback}
        onChange={(event) => setFeedback(event.target.value)}
        style={S.feedback}
        aria-label="审批反馈"
      />
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <button
          type="button"
          className="btn-primary subagent-approve"
          data-testid="subagent-approve"
          disabled={busy}
          onClick={() =>
            onApprove(approval.approval_id, {
              actor,
              reason: requiresHuman ? "HUD 人工批准" : "HUD 父代理批准",
            })
          }
          style={S.primary}
        >
          {busy ? "处理中…" : requiresHuman ? "人工允许" : "允许"}
        </button>
        <button
          type="button"
          className="subagent-reject"
          data-testid="subagent-reject"
          disabled={busy}
          onClick={() =>
            onReject(approval.approval_id, {
              actor,
              reason: requiresHuman ? "HUD 人工拒绝" : "HUD 父代理拒绝",
              feedback: feedback.trim(),
            })
          }
          style={S.danger}
        >
          {requiresHuman ? "人工拒绝" : "拒绝"}
        </button>
        <span style={S.muted}>
          {requiresHuman ? "以人工身份记录决定" : "以父代理身份决定；拒绝可附反馈"}
        </span>
      </div>
    </div>
  );
}

export function SubagentTimeline({
  subagents,
  approvals = [],
  parents = [],
  serverTime,
  nowMs,
  disconnected = false,
  parentWorking,
  deciding = {},
  onApprove,
  onReject,
  onInterrupt,
  onCancel,
  onSelect,
}: SubagentTimelineProps) {
  const nowSec = nowMs != null ? nowMs / 1000 : serverTime != null ? serverTime : Date.now() / 1000;

  const pendingApprovals = useMemo(
    () => approvals.filter((item) => (item.status || "pending") === "pending"),
    [approvals],
  );

  const groups = useMemo(() => {
    const order: string[] = [];
    const byParent = new Map<string, SubagentRow[]>();
    for (const row of subagents) {
      const parent = parentOf(row);
      if (!byParent.has(parent)) {
        byParent.set(parent, []);
        order.push(parent);
      }
      byParent.get(parent)!.push(row);
    }
    const parentMeta = new Map(parents.map((item) => [item.name, item]));
    return order.map((parent) => {
      const rows = byParent.get(parent) || [];
      const active = rows.filter((row) => isActiveStatus(String(row.status))).length;
      const meta = parentMeta.get(parent);
      return {
        parent,
        rows,
        active,
        // The parent line keeps "继续工作中" while a child is active or when the
        // parent turn itself is still running (parentWorking prop).
        working: meta?.working ?? (active > 0 || Boolean(parentWorking)),
        waitingApproval: meta?.waiting_approval ?? rows.filter((row) => row.status === "waiting_parent_approval").length,
      };
    });
  }, [subagents, parents, parentWorking]);

  const anyActive = subagents.some((row) => isActiveStatus(String(row.status)));
  const parentStillWorking = parentWorking != null ? parentWorking : anyActive;
  const runningCount = subagents.filter((row) => row.status === "running").length;
  const activeCount = subagents.filter((row) => isActiveStatus(String(row.status))).length;

  // Approvals that do not match any visible row still need a decision.
  const matchedApprovalIds = new Set<string>();
  for (const row of subagents) {
    const approval = findPendingApproval(row, pendingApprovals);
    if (approval) matchedApprovalIds.add(approval.approval_id);
  }
  const orphanApprovals = pendingApprovals.filter((item) => !matchedApprovalIds.has(item.approval_id));

  if (
    subagents.length === 0 &&
    pendingApprovals.length === 0 &&
    orphanApprovals.length === 0 &&
    !disconnected
  ) {
    return null;
  }

  return (
    <section
      className="subagent-timeline"
      data-testid="subagent-timeline"
      aria-label="子 agent 时间线"
      style={S.root}
    >
      <div className="subagent-timeline-head" data-testid="subagent-header" style={S.header}>
        <span>子 agent</span>
        <span style={S.muted}>
          {activeCount > 0 ? `${activeCount} 个进行中` : "无进行中"}
          {runningCount > 0 ? `（运行中 ${runningCount}）` : ""}
          {pendingApprovals.length > 0 ? ` · ${pendingApprovals.length} 项待审批` : ""}
        </span>
        {disconnected ? (
          <span data-testid="subagent-disconnected-header" style={S.disconnected}>
            <RedX testId="subagent-disconnected" /> 连接断开，状态可能不是最新
          </span>
        ) : null}
      </div>

      {groups.map((group) => {
        const title =
          group.parent === "parent" ? "父会话 parent" : `父会话 ${group.parent}`;
        return (
          <div
            key={group.parent}
            className="subagent-parent-group"
            data-testid="subagent-parent-group"
            data-parent={group.parent}
          >
            <div
              className="subagent-parent"
              data-testid="subagent-parent"
              data-parent={group.parent}
              data-working={group.working ? "1" : "0"}
              style={S.parentLine}
            >
              <span>{title}</span>
              <span
                data-testid="subagent-parent-state"
                style={{ ...S.badge, color: group.working ? "#15803d" : "#6b7280" }}
              >
                {group.working ? "继续工作中" : "空闲"}
              </span>
              {group.active > 0 ? <span style={S.muted}>子 agent 运行中 {group.active}</span> : null}
              {group.waitingApproval > 0 ? (
                <span style={S.muted}>待审批 {group.waitingApproval}</span>
              ) : null}
              {parentStillWorking && group.active === 0 && group.working ? (
                <span style={S.muted}>父对话未被阻塞</span>
              ) : null}
            </div>

            {group.rows.map((row, index) => {
              const status = String(row.status || "");
              const approval = findPendingApproval(row, pendingApprovals);
              const requiresHuman = Boolean(approval?.requires_human || row.requires_human);
              const rowDisconnected =
                disconnected || Boolean(row.disconnected) || row.connection_state === "disconnected";
              const active = isActiveStatus(status);
              const waiting = status === "waiting" || status === "waiting_parent_approval";
              const waitSeconds = resolveWaitSeconds(row, approval, nowSec);
              const canInterrupt = active || status === "waiting_parent_approval";
              // Failed/interrupted children are retried (or closed) rather than
              // cancelled from the HUD; accepted/cancelled rows are terminal.
              const canCancel = [
                "queued", "running", "waiting", "waiting_parent_approval", "rejected",
              ].includes(status);
              const color = STATUS_COLORS[status] || "#6b7280";
              const isLast = index === group.rows.length - 1;
              const depth = depthOf(row, group.parent);
              const sessionId = row.child_session_id || row.session_id || "";
              const busy = Boolean(deciding[approval?.approval_id || row.approval_id || ""]);
              return (
                <div key={row.id || row.name}>
                  <div
                    className="subagent-row"
                    data-testid="subagent-row"
                    data-agent={row.name}
                    data-status={status}
                    data-parent={group.parent}
                    style={{ ...S.row, marginLeft: 4 + Math.max(0, depth - 1) * 14 }}
                  >
                    <span aria-hidden="true" style={{ color: "#9ca3af" }}>{isLast ? "└─" : "├─"}</span>
                    <span aria-hidden="true" style={{ color, fontWeight: 700 }}>
                      {STATUS_DOTS[status] || "•"}
                    </span>
                    <button
                      type="button"
                      className="subagent-node"
                      data-testid="subagent-node"
                      data-agent={row.name}
                      title={`跳转到子 agent 会话${sessionId ? ` ${sessionId}` : ""}`}
                      onClick={() => onSelect?.(row)}
                      style={S.node}
                    >
                      {row.name}
                    </button>
                    {row.title ? <span style={S.muted}>{row.title}</span> : null}
                    <span
                      className="subagent-status"
                      data-testid="subagent-status"
                      data-status={status}
                      style={{ ...S.badge, color }}
                    >
                      {statusLabel(status)}
                    </span>
                    {row.approval_status === "approved" || status === "approved" || status === "done" ? (
                      <span style={{ ...S.badge, color: "#15803d" }} data-testid="subagent-accepted">
                        已接受
                      </span>
                    ) : null}
                    {waiting ? (
                      <span data-testid="subagent-wait" style={S.muted}>
                        {formatWaitMinutes(waitSeconds)}
                      </span>
                    ) : null}
                    {requiresHuman ? (
                      <span data-testid="subagent-human-badge" style={{ ...S.badge, color: "#b91c1c" }}>
                        需人工审批
                      </span>
                    ) : null}
                    {rowDisconnected ? (
                      <span data-testid="subagent-row-disconnected" style={S.disconnected}>
                        <RedX testId={`subagent-disconnected-row-${row.name}`} /> 连接断开
                      </span>
                    ) : null}
                    {status === "waiting_parent_approval" && !approval ? (
                      <span style={S.muted} data-testid="subagent-waiting-approval-hint">
                        待父代理审批…
                      </span>
                    ) : null}
                    {row.error && status === "failed" ? (
                      <span style={{ color: "#b91c1c" }} data-testid="subagent-error">{row.error}</span>
                    ) : null}
                    {canInterrupt ? (
                      <button
                        type="button"
                        className="subagent-interrupt"
                        data-testid="subagent-interrupt"
                        data-agent={row.name}
                        onClick={() => onInterrupt(row.name)}
                        style={S.button}
                        title="打断当前回合（可重试）"
                      >
                        打断
                      </button>
                    ) : null}
                    {canCancel ? (
                      <button
                        type="button"
                        className="subagent-cancel"
                        data-testid="subagent-cancel"
                        data-agent={row.name}
                        onClick={() => onCancel(row.name)}
                        style={S.danger}
                        title="取消子 agent（不可恢复）"
                      >
                        取消
                      </button>
                    ) : null}
                    {row.attempt && row.attempt > 1 ? <span style={S.muted}>第 {row.attempt} 次尝试</span> : null}
                  </div>
                  {approval ? (
                    <ApprovalCard
                      approval={approval}
                      row={row}
                      nowSec={nowSec}
                      busy={busy}
                      onApprove={onApprove}
                      onReject={onReject}
                    />
                  ) : null}
                </div>
              );
            })}
          </div>
        );
      })}

      {orphanApprovals.map((approval) => (
        <ApprovalCard
          key={approval.approval_id}
          approval={approval}
          nowSec={nowSec}
          busy={Boolean(deciding[approval.approval_id])}
          onApprove={onApprove}
          onReject={onReject}
        />
      ))}
    </section>
  );
}

export default SubagentTimeline;
