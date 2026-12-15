// Computer-use trace rendered INSIDE the assistant bubble that requested the
// actions: inline approval cards, per-action rows and screenshot thumbnails.
import { useState } from "react";
import { api } from "../lib/api";
import type { CuaAction, CuaEvent } from "../lib/api";

export function fmtCuaRemaining(seconds: number): string {
  if (seconds <= 0) return "已超时";
  if (seconds < 60) return `${seconds} 秒后自动拒绝`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒后自动拒绝`;
}

export const CUA_STATUS_LABEL: Record<string, string> = {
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

const ACTION_LABELS: Record<string, string> = {
  click: "点击",
  type: "输入文字",
  key: "按键",
  scroll: "滚动",
  drag: "拖动",
  screenshot: "截图",
  wait: "等待",
};

const APP_LABELS: Record<string, string> = {
  notepad: "记事本",
  desktop: "桌面",
  fake: "模拟应用",
};

export function cuaActionLabel(action: string): string {
  return ACTION_LABELS[action] || action;
}

export function cuaAppLabel(app: string): string {
  return APP_LABELS[app] || app;
}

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
    <div
      className={"cua-approval-card cua-" + action.status + (remaining <= 15 ? " urgent" : "")}
      role="alert"
      aria-label={`电脑操作待审批 ${action.app} ${action.action}`}
    >
      <div className="cua-approval-head">
        <span className="cua-badge">电脑操作待审批</span>
        <strong className="cua-app">{cuaAppLabel(action.app)}</strong>
        <span className="cua-action">{cuaActionLabel(action.action)}</span>
        <span className="cua-time">{fmtCuaRemaining(remaining)}</span>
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
          <button
            type="button"
            className="btn-primary cua-allow"
            disabled={busy}
            onClick={() => onDecide(action.action_id, true, reason.trim())}
          >
            {busy ? "处理中…" : "允许"}
          </button>
          <button
            type="button"
            className="cua-deny"
            disabled={busy}
            onClick={() => onDecide(action.action_id, false, reason.trim())}
          >
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}

export function CuaTrace({
  actions,
  approvals = [],
  events = [],
  serverOffset = 0,
  busy = {},
  error = "",
  pending = false,
  embedded = false,
  onDecide,
  onOpenImage,
}: {
  actions: CuaAction[];
  approvals?: CuaAction[];
  events?: CuaEvent[];
  serverOffset?: number;
  busy?: Record<string, boolean>;
  error?: string;
  pending?: boolean;
  /** Inside a unified Bubble: the flow header already carries the label. */
  embedded?: boolean;
  onDecide?: (actionId: string, allow: boolean, reason: string) => void;
  onOpenImage?: (src: string, alt: string) => void;
}) {
  if (!actions.length && !approvals.length && !error) return null;
  const serverNow = Date.now() + serverOffset;
  return (
    <div className={"cua-trace" + (embedded ? " is-embedded" : "")} aria-label="电脑操作记录">
      {embedded ? (
        <div className="cua-embedded-head">
          <span className="cua-trace-title">{pending ? "正在操作电脑" : "操作记录"}</span>
          <span className="cua-count">{actions.length} 条动作</span>
        </div>
      ) : (
        <div className="cua-trace-head">
          <span className="cua-badge">电脑操作</span>
          <span className="cua-trace-title">{pending ? "正在操作电脑" : "操作记录"}</span>
          <span className="cua-count">{actions.length} 条动作</span>
        </div>
      )}
      {error ? <div className="cua-error">电脑操作状态读取失败：{error}</div> : null}
      {approvals.length ? (
        <div className="cua-approval-stack">
          {approvals.map((row) => (
            <CuaApprovalCard
              key={row.action_id}
              action={row}
              remaining={Math.max(0, Math.ceil(((row.expires_at || 0) * 1000 - serverNow) / 1000))}
              busy={!!busy[row.action_id]}
              onDecide={onDecide || (() => undefined)}
            />
          ))}
        </div>
      ) : null}
      {actions.length ? (
        <ul className="cua-trace-actions">
          {actions.map((row) => {
            const shotUrl = row.screenshot_url
              ? String(row.screenshot_url)
              : row.screenshot_sha256
                ? api.cuaScreenshotUrl(row.action_id, String(row.finished_at || row.screenshot_sha256 || ""))
                : "";
            const alt = `${cuaAppLabel(row.app)} ${cuaActionLabel(row.action)}`;
            return (
              <li key={row.action_id} className={"cua-action-row is-" + row.status}>
                <span className="cua-status">{CUA_STATUS_LABEL[row.status] || row.status}</span>
                <span className="cua-action-name">
                  {cuaAppLabel(row.app)} · {cuaActionLabel(row.action)}
                </span>
                {row.result ? <span className="cua-result-text">{row.result}</span> : null}
                {row.error ? <span className="cua-error-text">{row.error}</span> : null}
                {shotUrl ? (
                  <button
                    type="button"
                    className="cua-thumb-btn"
                    title="点开查看截图"
                    aria-label={`点开查看 ${alt}`}
                    onClick={() => onOpenImage?.(shotUrl, alt)}
                  >
                    <img src={shotUrl} alt={alt} loading="lazy" />
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {events.length ? (
        <details className="cua-events">
          <summary>审计事件（最近 {events.length} 条）</summary>
          <ul>
            {events
              .slice(-8)
              .reverse()
              .map((row, index) => (
                <li key={`${row.ts || ""}-${row.event || ""}-${index}`}>
                  <span className="cua-event-name">{row.event || "event"}</span>
                  <span>
                    {row.app ? cuaAppLabel(row.app) : ""} {row.action ? cuaActionLabel(row.action) : ""}{" "}
                    {row.status ? CUA_STATUS_LABEL[row.status] || row.status : ""}
                  </span>
                  {row.error ? <span className="cua-error-text">{row.error}</span> : null}
                </li>
              ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
