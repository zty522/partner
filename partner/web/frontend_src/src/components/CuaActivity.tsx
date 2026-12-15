// CUA approval cards + recent action/status stream + screenshot preview.
import { useState } from "react";
import { api } from "../lib/api";
import type { CuaAction, CuaEvent } from "../lib/api";

function fmtRemaining(seconds: number): string {
  if (seconds <= 0) return "已超时";
  if (seconds < 60) return `${seconds} 秒后自动拒绝`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒后自动拒绝`;
}

const STATUS_LABEL: Record<string, string> = {
  pending_approval: "待审批",
  approved: "已批准",
  queued: "已排队",
  running: "执行中",
  done: "已完成",
  failed: "失败",
  denied: "已拒绝",
  cancelled: "已取消",
  timed_out: "超时",
  expired: "审批过期",
  disconnected: "桥断线",
};

export function CuaApprovalCard({
  action,
  remaining,
  busy,
  onDecide,
}: {
  action: CuaAction;
  remaining: number;
  busy: boolean;
  onDecide: (actionId: string, allow: boolean, reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  const summary = JSON.stringify(action.params_summary || {});
  return (
    <div className={"cua-approval-card cua-" + action.status + (remaining <= 15 ? " urgent" : "")}
         role="alert" aria-label={`电脑操作待审批 ${action.app} ${action.action}`}>
      <div className="cua-approval-head">
        <span className="cua-badge">电脑操作待审批</span>
        <strong className="cua-app">{action.app}</strong>
        <span className="cua-action">{action.action}</span>
        <span className="cua-time">{fmtRemaining(remaining)}</span>
      </div>
      <div className="cua-approval-preview" title={summary}>
        <code>{summary === "{}" ? "（没有参数）" : summary}</code>
      </div>
      <input
        className="cua-reason"
        aria-label="审批理由"
        placeholder="理由（可选，会写入审计）"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
      />
      <div className="cua-approval-foot">
        <span className="cua-note">批准后本地桥才会执行；桥不能自批。</span>
        <div className="cua-actions">
          <button type="button" className="btn-primary cua-allow" disabled={busy}
                  onClick={() => onDecide(action.action_id, true, reason.trim())}>
            {busy ? "处理中…" : "允许"}
          </button>
          <button type="button" className="cua-deny" disabled={busy}
                  onClick={() => onDecide(action.action_id, false, reason.trim())}>
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}

export function CuaActivity({
  approvals,
  actions,
  events,
  serverOffset,
  busy,
  error,
  onDecide,
}: {
  approvals: CuaAction[];
  actions: CuaAction[];
  events: CuaEvent[];
  serverOffset: number;
  busy: Record<string, boolean>;
  error: string;
  onDecide: (actionId: string, allow: boolean, reason: string) => void;
}) {
  if (!approvals.length && !actions.length && !events.length && !error) return null;
  const serverNow = Date.now() + serverOffset;
  const recent = actions.slice(0, 6);
  const latestShot = recent.find((row) => row.screenshot_sha256 || row.screenshot);
  const activity = recent.filter((row) => row.status !== "pending_approval");
  return (
    <section className="cua-panel" aria-label="电脑操作">
      {error ? <div className="cua-error">电脑操作状态读取失败：{error}</div> : null}
      {approvals.length ? (
        <div className="cua-approval-stack">
          <div className="cua-panel-head">
            <strong>电脑操作审批</strong>
            <span className="cua-count">{approvals.length} 项待审批</span>
          </div>
          {approvals.map((row) => (
            <CuaApprovalCard
              key={row.action_id}
              action={row}
              remaining={Math.max(0, Math.ceil(((row.expires_at || 0) * 1000 - serverNow) / 1000))}
              busy={!!busy[row.action_id]}
              onDecide={onDecide}
            />
          ))}
        </div>
      ) : null}
      {activity.length || events.length ? (
        <div className="cua-activity">
          <div className="cua-panel-head">
            <strong>电脑操作动态</strong>
            <span className="cua-count">{activity.length} 条动作</span>
          </div>
          <div className="cua-activity-body">
            <ul className="cua-action-list">
              {activity.map((row) => (
                <li key={row.action_id} className={"cua-action-row is-" + row.status}>
                  <span className="cua-status">{STATUS_LABEL[row.status] || row.status}</span>
                  <span className="cua-action-name">{row.app} · {row.action}</span>
                  {row.error ? <span className="cua-error-text">{row.error}</span> : null}
                </li>
              ))}
            </ul>
            {latestShot ? (
              <figure className="cua-shot">
                <img
                  src={api.cuaScreenshotUrl(latestShot.action_id, String(latestShot.finished_at || latestShot.screenshot_sha256 || ""))}
                  alt={`CUA 截图预览 ${latestShot.app} ${latestShot.action}`}
                  loading="lazy"
                />
                <figcaption>
                  最新截图 · {latestShot.app}/{latestShot.action}
                  {latestShot.screenshot_sha256 ? ` · sha ${latestShot.screenshot_sha256.slice(0, 12)}…` : ""}
                </figcaption>
              </figure>
            ) : null}
          </div>
          {events.length ? (
            <details className="cua-events">
              <summary>审计事件流（最近 {events.length} 条）</summary>
              <ul>
                {events.slice(-8).reverse().map((row, index) => (
                  <li key={`${row.ts || ""}-${row.event || ""}-${index}`}>
                    <span className="cua-event-name">{row.event || "event"}</span>
                    <span>{row.app || ""} {row.action || ""} {row.status || ""}</span>
                    {row.error ? <span className="cua-error-text">{row.error}</span> : null}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
