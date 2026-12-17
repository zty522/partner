// Computer-use trace rendered INSIDE the assistant bubble that requested the
// actions.  Since 2026-12-17 the whole trace is part of the bubble's foldable
// process area; each action is its own collapsed-by-default row with a
// "具体执行" detail (params / result / error / decision / screenshot).
// Pending approval cards are NOT rendered in the bubble: since 2026-12-17 all
// pending approvals live in ApprovalDock directly above the composer.  Approval
// history stays in the action detail (已批准/已拒绝 + decided_by/reason).
import { useState } from "react";
import { api } from "../lib/api";
import type { CuaAction, CuaEvent } from "../lib/api";

export function fmtCuaRemaining(seconds: number): string {
  if (seconds <= 0) return "已超时";
  if (seconds < 60) return `${seconds} 秒后自动拒绝`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒后自动拒绝`;
}

export const CUA_STATUS_LABEL: Record<string, string> = {
  pending: "待审批",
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
  open: "打开文件",
  local_list: "列出目录",
  local_read: "读取文件",
  local_write: "写入文件",
  local_run: "运行命令",
};

const APP_LABELS: Record<string, string> = {
  notepad: "记事本",
  desktop: "桌面",
  excel: "Excel",
  fake: "模拟应用",
  local: "本机",
};

export function cuaActionLabel(action: string): string {
  return ACTION_LABELS[action] || action;
}

export function cuaAppLabel(app: string): string {
  return APP_LABELS[app] || app;
}

export function cuaActionKey(action: CuaAction, index: number): string {
  return String(action.action_id || `action-${index}`);
}

export function cuaScreenshotUrl(row: CuaAction): string {
  const explicit = row.screenshot_url ? String(row.screenshot_url) : "";
  if (explicit) return explicit;
  const sha = String(row.screenshot_sha256 || (row.screenshot && row.screenshot.sha256) || "");
  if (row.action_id && sha) {
    const ts = row.finished_at ?? row.screenshot_sha256 ?? row.action_id;
    return api.cuaScreenshotUrl(row.action_id, String(ts));
  }
  return "";
}

export function fmtCuaElapsed(ms: number | null | undefined): string {
  const value = Number(ms);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 1000) return `${Math.round(value)}ms`;
  return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}s`;
}

function paramText(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function paramRows(params: unknown): Array<[string, string]> {
  if (!params || typeof params !== "object" || Array.isArray(params)) return [];
  return Object.entries(params as Record<string, unknown>)
    .filter(([, value]) => value !== undefined)
    .map(([key, value]) => [key, paramText(value)] as [string, string]);
}

/** Readable key/value parameter block (never a raw JSON blob). */
export function CuaParams({ params }: { params: unknown }) {
  const rows = paramRows(params);
  if (!rows.length) return <span className="cua-empty">（无参数）</span>;
  return (
    <div className="cua-params">
      {rows.map(([key, value]) => (
        <div className="cua-param" key={key}>
          <span className="cua-param-key">{key}</span>
          <pre className="cua-param-val">{value}</pre>
        </div>
      ))}
    </div>
  );
}

function oneLine(value: unknown, max = 92): string {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function decisionLabel(action: CuaAction): string {
  const raw = String(action.decision || "").trim();
  if (!raw) return "";
  if (raw === "approved" || raw === "allow" || raw === "allowed") return "已批准";
  if (raw === "denied" || raw === "deny" || raw === "rejected") return "已拒绝";
  return raw;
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
      <div className="cua-approval-preview" title={oneLine(JSON.stringify(action.params_summary || {}), 300)}>
        <CuaParams params={action.params_summary} />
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

/** Pending approval stack; rendered outside the bubble fold by WorkBubble. */
export function CuaApprovals({
  approvals,
  serverOffset = 0,
  busy = {},
  onDecide,
}: {
  approvals: CuaAction[];
  serverOffset?: number;
  busy?: Record<string, boolean>;
  onDecide?: (actionId: string, allow: boolean, reason: string) => void;
}) {
  if (!approvals.length) return null;
  const serverNow = Date.now() + serverOffset;
  return (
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
  );
}

/** "具体执行" for one CUA action (also used for step.cua in flow steps). */
export function CuaActionDetail({
  action,
  onOpenImage,
}: {
  action: CuaAction;
  onOpenImage?: (src: string, alt: string) => void;
}) {
  const shotUrl = cuaScreenshotUrl(action);
  const alt = `${cuaAppLabel(action.app)} ${cuaActionLabel(action.action)}`;
  const decision = decisionLabel(action);
  const elapsed = fmtCuaElapsed(action.elapsed_ms);
  return (
    <div className="cua-action-detail">
      <div className="cua-detail-title">具体执行</div>
      <div className="cua-detail-field">
        <span className="cua-detail-label">参数</span>
        <CuaParams params={action.params_summary} />
      </div>
      {action.result ? (
        <div className="cua-detail-field">
          <span className="cua-detail-label">结果</span>
          <pre className="cua-result-full">{action.result}</pre>
        </div>
      ) : null}
      {action.error ? (
        <div className="cua-detail-field">
          <span className="cua-detail-label">错误</span>
          <div className="cua-error-text" role="alert">{action.error}</div>
        </div>
      ) : null}
      {decision || action.reason ? (
        <div className="cua-detail-field">
          <span className="cua-detail-label">审批</span>
          <span className="cua-decision">
            {decision || "—"}
            {action.reason ? ` · 理由：${action.reason}` : ""}
            {action.decided_by ? ` · 操作人：${action.decided_by}` : ""}
          </span>
        </div>
      ) : null}
      {shotUrl ? (
        <div className="cua-detail-field">
          <span className="cua-detail-label">截图</span>
          <button
            type="button"
            className="cua-thumb-btn cua-thumb-detail"
            title="点开查看截图"
            aria-label={`点开查看 ${alt}`}
            onClick={() => onOpenImage?.(shotUrl, alt)}
          >
            <img src={shotUrl} alt={alt} loading="lazy" />
          </button>
        </div>
      ) : null}
      <div className="cua-detail-meta">
        <span>动作 ID <code>{action.action_id}</code></span>
        {elapsed ? <span>耗时 {elapsed}</span> : null}
      </div>
    </div>
  );
}

/** Audit event list (collapsed by default); kept at the bottom of the trace. */
export function CuaEvents({ events }: { events: CuaEvent[] }) {
  if (!events.length) return null;
  return (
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
  );
}

/**
 * CUA action rows (each its own collapsed-by-default 2nd-level fold keyed by
 * action_id).  Shared by the legacy `CuaTrace` and by WorkBubble's
 * `computer_use.run` event detail in the unified trace.
 */
export function CuaActionRows({
  actions,
  expandedActions,
  onToggleAction,
  onOpenImage,
}: {
  actions: CuaAction[];
  expandedActions: Set<string>;
  onToggleAction: (key: string) => void;
  onOpenImage?: (src: string, alt: string) => void;
}) {
  if (!actions.length) return null;
  return (
    <ul className="cua-trace-actions">
      {actions.map((row, index) => {
        const key = cuaActionKey(row, index);
        const open = expandedActions.has(key);
        const alt = `${cuaAppLabel(row.app)} ${cuaActionLabel(row.action)}`;
        const elapsed = fmtCuaElapsed(row.elapsed_ms);
        const summary = oneLine(row.result || row.error || "");
        return (
          <li key={key} className={"cua-action-row is-" + row.status + (open ? " open" : "")}>
            <button
              type="button"
              className="cua-action-head"
              aria-expanded={open}
              title={open ? "收起具体执行" : "展开具体执行"}
              onClick={() => onToggleAction(key)}
            >
              <span className="cua-status">{CUA_STATUS_LABEL[row.status] || row.status}</span>
              <span className="cua-action-name">
                {cuaAppLabel(row.app)} · {cuaActionLabel(row.action)}
              </span>
              {elapsed ? <span className="cua-action-elapsed">{elapsed}</span> : null}
              {summary ? <span className="cua-action-summary">{summary}</span> : null}
              <span className="cua-action-caret" aria-hidden="true">{open ? "▾" : "▸"}</span>
            </button>
            {open ? (
              <CuaActionDetail action={row} onOpenImage={(src, name) => onOpenImage?.(src, name || alt)} />
            ) : null}
          </li>
        );
      })}
    </ul>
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
  expandedActions,
  onToggleAction,
  showEvents = true,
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
  /** Controlled expansion (WorkBubble keeps it across polls); internal when omitted. */
  expandedActions?: Set<string>;
  onToggleAction?: (key: string) => void;
  showEvents?: boolean;
}) {
  const [internalOpen, setInternalOpen] = useState<Set<string>>(() => new Set());
  if (!actions.length && !approvals.length && !error && !(showEvents && events.length)) return null;
  const openSet = expandedActions || internalOpen;
  const toggle = (key: string) => {
    if (onToggleAction) {
      onToggleAction(key);
      return;
    }
    setInternalOpen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };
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
      {error ? <div className="cua-error" role="alert">电脑操作状态读取失败：{error}</div> : null}
      {approvals.length ? (
        <CuaApprovals approvals={approvals} serverOffset={serverOffset} busy={busy} onDecide={onDecide} />
      ) : null}
      <CuaActionRows
        actions={actions}
        expandedActions={openSet}
        onToggleAction={toggle}
        onOpenImage={onOpenImage}
      />
      {showEvents ? <CuaEvents events={events} /> : null}
    </div>
  );
}
