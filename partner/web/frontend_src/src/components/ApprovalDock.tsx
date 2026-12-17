// Approval dock shown directly above the composer (2026-12-17).
//
// All pending approvals live here, never in the assistant bubble:
//   - CUA actions (manual mode): app · action label, params, countdown,
//     允许 (reason 网页手动批准) / 拒绝 (reason 网页手动拒绝);
//   - generic tool-call approvals (/api/agent/approvals) with the same
//     allow/deny contract as before.
// Empty when nothing is pending, so the composer does not shift.
import type { ApprovalRecord, CuaAction } from "../lib/api";
import { CuaParams, cuaActionLabel, cuaAppLabel, fmtCuaRemaining } from "./CuaActivity";

function fmtRemaining(seconds: number): string {
  if (seconds <= 0) return "已超时";
  if (seconds < 60) return `${seconds} 秒后自动拒绝`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return `${minutes} 分 ${rest} 秒后自动拒绝`;
}

function GenericApprovalCard({
  record,
  remaining,
  busy,
  onDecide,
}: {
  record: ApprovalRecord;
  remaining: number;
  busy: boolean;
  onDecide: (approvalId: string, allow: boolean) => void;
}) {
  return (
    <div
      className={"approval-card" + (remaining <= 15 ? " urgent" : "")}
      role="alert"
      data-testid="approval-dock-generic"
    >
      <div className="approval-head">
        <span className="approval-badge">待审批工具调用</span>
        <strong className="approval-tool">{record.tool}</strong>
        <span className="approval-time">{fmtRemaining(remaining)}</span>
      </div>
      <div className="approval-preview" title={record.preview || ""}>
        <code>{record.preview || "（没有参数）"}</code>
      </div>
      <div className="approval-foot">
        <span className="approval-note">
          该工具会写文件或执行命令，允许后这一轮才会继续。
        </span>
        <div className="approval-actions">
          <button
            type="button"
            className="btn-primary approval-allow"
            disabled={busy}
            onClick={() => onDecide(record.approval_id, true)}
          >
            {busy ? "处理中…" : "允许"}
          </button>
          <button
            type="button"
            className="approval-deny"
            disabled={busy}
            onClick={() => onDecide(record.approval_id, false)}
          >
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}

export interface ApprovalDockProps {
  /** Generic tool-call approvals from GET /api/agent/approvals. */
  approvals: ApprovalRecord[];
  approvalsError?: string;
  serverOffsetMs?: number;
  deciding?: Record<string, boolean>;
  onDecideApproval: (approvalId: string, allow: boolean) => void;
  /** Pending CUA actions from GET /api/cua/approvals (manual approval). */
  cuaApprovals: CuaAction[];
  cuaServerOffsetMs?: number;
  cuaDeciding?: Record<string, boolean>;
  cuaError?: string;
  onDecideCua: (actionId: string, allow: boolean, reason: string) => void;
}

export function ApprovalDock({
  approvals,
  approvalsError = "",
  serverOffsetMs = 0,
  deciding = {},
  onDecideApproval,
  cuaApprovals,
  cuaServerOffsetMs = 0,
  cuaDeciding = {},
  cuaError = "",
  onDecideCua,
}: ApprovalDockProps) {
  const hasGeneric = approvals.length > 0 || Boolean(approvalsError);
  const hasCua = cuaApprovals.length > 0 || Boolean(cuaError);
  if (!hasGeneric && !hasCua) return null;
  const total = approvals.length + cuaApprovals.length;
  const serverNow = Date.now() + serverOffsetMs;
  const cuaNow = Date.now() + cuaServerOffsetMs;
  return (
    <section className="approval-dock" data-testid="approval-dock" aria-label="需要你审批">
      <div className="approval-dock-head">
        <span className="approval-dock-title">需要你审批</span>
        {total > 0 ? (
          <span className="approval-dock-count" data-testid="approval-dock-count">{total} 项等待处理</span>
        ) : null}
        <span className="approval-dock-hint">处理完这一轮才会继续</span>
      </div>
      {cuaError ? (
        <div className="approval-error" data-testid="approval-dock-cua-error">审批队列读取失败：{cuaError}</div>
      ) : null}
      {cuaApprovals.length ? (
        <div className="cua-approval-stack" data-testid="cua-dock-stack">
          {cuaApprovals.map((row) => {
            // 2026-12-17: manual CUA approvals never auto-expire/auto-close
            // (expires_at == 0 means "no expiry"): no countdown, stay until the
            // user clicks 允许/拒绝.
            const expiresRaw = Number(row.expires_at || 0);
            const hasExpiry = expiresRaw > 0;
            const remaining = hasExpiry
              ? Math.max(0, Math.ceil((expiresRaw * 1000 - cuaNow) / 1000))
              : 0;
            const busy = !!cuaDeciding[row.action_id];
            return (
              <div
                className={"cua-approval-card cua-dock-card" + (hasExpiry && remaining <= 15 ? " urgent" : "")}
                key={row.action_id}
                data-testid="cua-dock-approval"
                data-action-id={row.action_id}
                data-app={row.app}
                data-action={row.action}
              >
                <div className="cua-approval-head">
                  <span className="cua-badge">电脑操作</span>
                  <span className="cua-app">{cuaAppLabel(row.app)}</span>
                  <span className="cua-dot" aria-hidden="true">·</span>
                  <span className="cua-action">{cuaActionLabel(row.action)}</span>
                  <span className="cua-time" data-testid="cua-dock-waiting">
                    {hasExpiry ? fmtCuaRemaining(remaining) : "等待你处理"}
                  </span>
                </div>
                <div className="cua-approval-preview">
                  <CuaParams params={row.params_summary} />
                </div>
                <div className="cua-approval-foot">
                  <span className="cua-note">
                    {row.reason
                      ? `审批理由：${row.reason}`
                      : "允许后由已配对的本地桥执行该动作；拒绝后这一轮不会执行它。"}
                  </span>
                  <div className="cua-actions">
                    <button
                      type="button"
                      className="btn-primary cua-allow"
                      data-testid="cua-dock-allow"
                      disabled={busy}
                      onClick={() => onDecideCua(row.action_id, true, "网页手动批准")}
                    >
                      {busy ? "处理中…" : "允许"}
                    </button>
                    <button
                      type="button"
                      className="cua-deny"
                      data-testid="cua-dock-deny"
                      disabled={busy}
                      onClick={() => onDecideCua(row.action_id, false, "网页手动拒绝")}
                    >
                      拒绝
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
      {approvalsError ? (
        <div className="approval-error" data-testid="approval-dock-generic-error">
          审批队列读取失败：{approvalsError}
        </div>
      ) : null}
      {approvals.map((row) => {
        const remaining = Math.max(
          0,
          Math.ceil((row.expires_at * 1000 - serverNow) / 1000),
        );
        return (
          <GenericApprovalCard
            key={row.approval_id}
            record={row}
            remaining={remaining}
            busy={!!deciding[row.approval_id]}
            onDecide={onDecideApproval}
          />
        );
      })}
    </section>
  );
}
