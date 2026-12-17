// Unified trace renderer for the "计划 + Flow 框 + 事件" bubble:
//   trace items in order -> plan blocks (.flow-plan) -> flow boxes (.flow-box)
//   -> event rows (.flow-event-row, collapsed by default) -> 具体执行 detail
//   (incl. CUA action rows inside computer_use.run, collapsed by default).
// All fold state lives in WorkBubble (keyed by flow_id/event_id/action_id) so
// it survives 2s polls and bubble fold/unfold.
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { copyToClipboard } from "../lib/clipboard";
import { fmtClock } from "../lib/labels";
import {
  eventStatusLabel,
  eventTimeText,
  flowBoxKey,
  flowBoxName,
  flowDisplayLabel,
  flowEventCount,
  flowEventKey,
  flowStatusLabel,
  flowTimeText,
  flowVersionText,
  planBlockTitle,
  statusCssKey,
  stringList,
} from "../lib/trace";
import type {
  BubbleFlow,
  BubbleFlowEvent,
  BubbleFlowEventDetail,
  BubblePlanBlock,
  BubbleTraceItem,
  CuaAction,
} from "../lib/api";
import { CuaActionRows } from "./CuaActivity";

export interface FlowTraceProps {
  trace: BubbleTraceItem[];
  /** Flow boxes default expanded: only explicitly closed flow_id keys live here. */
  closedFlows: Set<string>;
  /** Event rows default collapsed: only explicitly opened keys live here. */
  expandedEvents: Set<string>;
  /** CUA action rows default collapsed: only explicitly opened action_ids live here. */
  expandedActions: Set<string>;
  onToggleFlow: (key: string) => void;
  onToggleEvent: (key: string) => void;
  onToggleAction: (key: string) => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
}

function str(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : String(value);
}

function clip(value: unknown, max = 200): string {
  const raw = str(value).replace(/\s+/g, " ").trim();
  return raw.length > max ? `${raw.slice(0, max)}…` : raw;
}

function CopyButton({ value, field }: { value: string; field: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );
  const copy = async () => {
    if (!value) return;
    await copyToClipboard(value);
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };
  return (
    <button
      type="button"
      className={"flow-copy-btn" + (copied ? " is-copied" : "")}
      data-copy-field={field}
      aria-label={`复制 ${field}`}
      title={`复制 ${field}`}
      onClick={() => void copy()}
    >
      {copied ? "已复制" : "复制"}
    </button>
  );
}

function DetailField({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flow-event-field">
      <span className="flow-event-field-label">{label}</span>
      <div className="flow-event-field-val">{children}</div>
    </div>
  );
}

function DetailList({ items, ordered = false }: { items: string[]; ordered?: boolean }) {
  if (!items.length) return null;
  const Tag = ordered ? "ol" : "ul";
  return (
    <Tag className="flow-event-bullets">
      {items.map((item, index) => (
        <li key={`${index}-${item}`}>{item}</li>
      ))}
    </Tag>
  );
}

function planFlows(plan: BubblePlanBlock): string[] {
  if (!Array.isArray(plan.flows)) return [];
  return plan.flows.map((item) => str(item).trim()).filter(Boolean);
}

function planSteps(plan: BubblePlanBlock): string[] {
  if (!Array.isArray(plan.steps)) return [];
  return plan.steps.map((item) => str(item).trim()).filter(Boolean);
}

// The backend projection often repeats the same narrative in headline /
// outcome / answer (and a clipped one-line preview in summary).  In the
// expanded detail each distinct text is shown once; the event head already
// carries the one-line summary.
function normText(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function redundantText(value: string, others: string[]): boolean {
  const normalized = normText(value);
  if (!normalized) return true;
  const core = normalized.replace(/…+$/, "");
  for (const other of others) {
    const otherNorm = normText(other);
    if (!otherNorm) continue;
    if (normalized === otherNorm) return true;
    if (core && core === otherNorm.replace(/…+$/, "")) return true;
    if (normalized.endsWith("…") && core.length >= 8 && otherNorm.startsWith(core)) return true;
  }
  return false;
}

const PLAN_REASON_LOCAL: Array<[RegExp, string]> = [
  [
    /no deterministic trigger contract is fully satisfied/i,
    "没有满足触发条件的确定性下一步",
  ],
  [
    /objective looks complete but a critical gap remains[^.]*\.?/i,
    "大目标看似完成但仍有关键缺口，继续下一步",
  ],
  [
    /settled evidence supports one bounded executable project iteration/i,
    "已结算证据支持再执行一轮有界的项目迭代",
  ],
];

function planReasonView(reason: string): { primary: string; raw: string } {
  const raw = reason.trim();
  if (!raw) return { primary: "", raw: "" };
  for (const [pattern, localized] of PLAN_REASON_LOCAL) {
    if (pattern.test(raw)) return { primary: localized, raw };
  }
  return { primary: raw, raw: "" };
}

function planDecisionText(route: string): string {
  const value = route.trim().toLowerCase();
  if (value === "continue") return "继续（continue）";
  if (value === "complete") return "完成（complete）";
  return route.trim() || "下一步";
}

function includesText(haystack: string, needle: string): boolean {
  const n = normText(needle);
  if (!n) return false;
  const h = normText(haystack);
  return h.includes(n) || h.replace(/；/g, "").includes(n.replace(/；/g, ""));
}

function PlanBlockView({ plan }: { plan: BubblePlanBlock }) {
  const kind = str(plan.kind);
  const rawTitle = str(plan.title);
  const title = kind === "route" ? (rawTitle || "下一步决策") : rawTitle || planBlockTitle(plan);
  const atText = str(plan.at);
  const atClock = fmtClock(plan.at);
  const flows = planFlows(plan);
  const steps = planSteps(plan);
  const text = str(plan.text);
  const goal = str(plan.goal);
  const route = str(plan.route);
  const reason = str(plan.reason);
  const nextGoals = stringList(plan.next_goals);
  const reasonView = planReasonView(reason);
  const isRoute = kind === "route";
  const shortUserEntry =
    kind === "entry" &&
    flows.length > 0 &&
    flows.every((name) => name === "direct_answer" || name === "computer_use" || name === "quick_action");
  // Goal is shown once: in text if the backend already included it, else as a
  // single row (never both). Short user flows (direct/cua) omit it entirely —
  // it is just the user's own request.
  const goalInText = includesText(text, goal) || steps.some((step) => includesText(step, goal));
  const showGoalRow = Boolean(goal) && !isRoute && !goalInText && !shortUserEntry;
  const decision = isRoute ? planDecisionText(route) : route ? planDecisionText(route) : "";
  const nextTargets = nextGoals.length ? nextGoals : goal ? [goal] : [];
  const nextFlowText = flows.length ? `继续 flow ${flows.join("、")}` : "按下一轮目标继续";

  return (
    <section className="flow-plan" data-plan-kind={kind} data-testid="plan-block">
      <div className="flow-plan-head">
        <span className="flow-plan-badge">{isRoute ? "下一步" : "计划"}</span>
        <span className="flow-plan-title">{title}</span>
        {atClock ? (
          <time className="flow-plan-time" title={atText}>{atClock}</time>
        ) : null}
      </div>
      {flows.length ? (
        <div className="flow-plan-flows" aria-label="计划中的 flow">
          <span className="flow-plan-flows-label">flow</span>
          {flows.map((name, index) => (
            <span className="flow-plan-chip" data-flow-name={name} key={`${name}-${index}`}>{name}</span>
          ))}
        </div>
      ) : null}
      {isRoute ? (
        <>
          <div className="flow-plan-decision">
            决定：<b>{decision}</b>
          </div>
          {route.trim().toLowerCase() === "continue" && nextTargets.length ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">下一轮目标：</span>
              <span className="flow-plan-val">
                {nextTargets.map((item, index) => (
                  <span className="flow-plan-goal" key={`${index}-${item}`}>
                    {index ? "；" : ""}{item}
                  </span>
                ))}
              </span>
            </div>
          ) : null}
          {route.trim().toLowerCase() === "continue" ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">下一步：</span>
              <span className="flow-plan-val">{nextFlowText}</span>
            </div>
          ) : null}
          {reasonView.primary ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">原因：</span>
              <span className="flow-plan-val">
                <span className="flow-plan-reason">{reasonView.primary}</span>
                {reasonView.raw ? (
                  <span className="flow-plan-reason-raw">（原文：{reasonView.raw}）</span>
                ) : null}
              </span>
            </div>
          ) : null}
        </>
      ) : (
        <>
          {text ? <p className="flow-plan-text">{text}</p> : null}
          {steps.length ? (
            <ol className="flow-plan-steps">
              {steps.map((step, index) => (
                <li key={`${index}-${step}`}>{step}</li>
              ))}
            </ol>
          ) : null}
          {showGoalRow ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">目标：</span>
              <span className="flow-plan-val">{goal}</span>
            </div>
          ) : null}
          {kind === "round" && decision ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">决定：</span>
              <span className="flow-plan-val">{decision}</span>
            </div>
          ) : null}
          {reasonView.primary ? (
            <div className="flow-plan-row">
              <span className="flow-plan-key">原因：</span>
              <span className="flow-plan-val">{reasonView.primary}</span>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}

function describeItem(item: unknown): string {
  if (item === null || item === undefined) return "";
  if (typeof item === "string") return clip(item, 240);
  if (typeof item === "number" || typeof item === "boolean") return String(item);
  if (typeof item === "object") {
    const value = item as Record<string, unknown>;
    const name = value.name ?? value.title ?? value.artifact_id ?? value.ref ?? value.id ?? value.url;
    if (name !== undefined && name !== null && str(name).trim()) return clip(name, 240);
    try {
      return clip(JSON.stringify(item), 240);
    } catch {
      return clip(String(item), 240);
    }
  }
  return clip(String(item), 240);
}

function metricRows(metrics: unknown): Array<[string, string]> {
  if (!metrics || typeof metrics !== "object" || Array.isArray(metrics)) return [];
  const rows: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(metrics as Record<string, unknown>)) {
    if (value === undefined) continue;
    let display = "";
    if (typeof value === "string") display = value;
    else {
      try {
        display = JSON.stringify(value);
      } catch {
        display = String(value);
      }
    }
    rows.push([key, display]);
  }
  return rows;
}

function EventDetail({
  event,
  expandedActions,
  onToggleAction,
  onOpenImage,
}: {
  event: BubbleFlowEvent;
  expandedActions: Set<string>;
  onToggleAction: (key: string) => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
}) {
  const detail: BubbleFlowEventDetail =
    event.detail && typeof event.detail === "object" ? event.detail : {};
  const eventId = str(event.event_id);
  const nodeId = str(event.node_id);
  const eventType = str(event.event_type);
  const headline = str(detail.headline);
  const summaryCandidate = str(detail.summary) || str(event.summary);
  const outcomeRaw = str(detail.outcome);
  const claims = stringList(detail.claims);
  const plan = stringList(detail.plan);
  const steps = stringList(detail.steps);
  const goal = str(detail.goal);
  const detailFlows = stringList(detail.flows);
  const rawBodyText = str(detail.text);
  const rawAnswer = str(detail.answer);
  const route = str(detail.route);
  const reason = str(detail.reason);
  const nextGoals = stringList(detail.next_goals);
  const outputExcerpt = str(detail.output_excerpt);
  const errorText = str(event.error) || str((detail as Record<string, unknown>).error);
  const actions: CuaAction[] = Array.isArray(detail.actions)
    ? detail.actions.filter((row): row is CuaAction => !!row && typeof row === "object")
    : [];
  const artifacts = Array.isArray(detail.artifacts) ? detail.artifacts : [];
  const evidence = Array.isArray(detail.evidence_refs) ? detail.evidence_refs : [];
  const metrics = metricRows(detail.metrics);
  const cuaSessionId = str(detail.cua_session_id);

  const metaRows: Array<{ field: string; display: string; copy: string }> = [];
  if (eventId) metaRows.push({ field: "event_id", display: eventId, copy: eventId });
  if (nodeId) metaRows.push({ field: "node_id", display: nodeId, copy: nodeId });
  if (eventType) metaRows.push({ field: "event_type", display: eventType, copy: eventType });
  if (event.attempt !== null && event.attempt !== undefined) {
    metaRows.push({ field: "attempt", display: String(event.attempt), copy: String(event.attempt) });
  }
  const startedRaw = str(event.started_at);
  if (startedRaw) metaRows.push({ field: "started_at", display: startedRaw, copy: startedRaw });
  const finishedRaw = str(event.finished_at);
  if (finishedRaw) metaRows.push({ field: "finished_at", display: finishedRaw, copy: finishedRaw });
  const durationMs = Number(event.duration_ms);
  if (event.duration_ms !== null && event.duration_ms !== undefined && Number.isFinite(durationMs)) {
    // The backend may send fractional milliseconds; show a readable value but
    // copy the exact raw number.
    const displayMs = Number.isInteger(durationMs) ? String(durationMs) : durationMs.toFixed(1);
    metaRows.push({ field: "duration_ms", display: `${displayMs} ms`, copy: String(event.duration_ms) });
  }
  if (cuaSessionId) metaRows.push({ field: "cua_session_id", display: cuaSessionId, copy: cuaSessionId });

  // Show `text`/`answer` once each: when only one exists it is the正文, when
  // both differ show 正文 + 回答; identical values render once.  Identical
  // narrative across headline/outcome/summary/text/answer is also shown once.
  const primaryText = rawBodyText || rawAnswer;
  const primaryTextLabel = rawBodyText ? "正文" : "回答";
  const secondaryAnswer =
    rawBodyText && rawAnswer && !redundantText(rawAnswer, [rawBodyText]) ? rawAnswer : "";
  // Dedupe priority: headline > body > outcome > summary.  A later section is
  // skipped when its text repeats an earlier one (real projections often make
  // headline == outcome == answer and summary a clipped preview of headline).
  const showBody = Boolean(primaryText) && !redundantText(primaryText, [headline]);
  const showOutcome = Boolean(outcomeRaw) && !redundantText(outcomeRaw, [headline, primaryText]);
  const showSummary =
    Boolean(summaryCandidate) &&
    !redundantText(summaryCandidate, [headline, primaryText, outcomeRaw]);

  return (
    <div className="flow-event-detail">
      <div className="flow-detail-title">具体执行</div>

      {headline ? <div className="flow-event-headline">{headline}</div> : null}
      {showSummary ? (
        <DetailField label="摘要">
          <span className="flow-event-summary-text">{summaryCandidate}</span>
        </DetailField>
      ) : null}
      {showOutcome ? (
        <DetailField label="结果">
          <span className="flow-event-outcome">{outcomeRaw}</span>
        </DetailField>
      ) : null}
      {claims.length ? (
        <DetailField label="要点">
          <DetailList items={claims} />
        </DetailField>
      ) : null}

      {plan.length ? (
        <DetailField label="计划">
          <DetailList items={plan} ordered />
        </DetailField>
      ) : null}
      {steps.length ? (
        <DetailField label="步骤">
          <DetailList items={steps} ordered />
        </DetailField>
      ) : null}
      {goal ? (
        <DetailField label="目标">
          <span className="flow-event-goal">{goal}</span>
        </DetailField>
      ) : null}
      {detailFlows.length ? (
        <DetailField label="flow">
          <div className="flow-plan-flows">
            {detailFlows.map((name, index) => (
              <span className="flow-plan-chip" data-flow-name={name} key={`${name}-${index}`}>{name}</span>
            ))}
          </div>
        </DetailField>
      ) : null}

      {showBody ? (
        <DetailField label={primaryTextLabel}>
          <pre className="flow-event-text">{primaryText}</pre>
        </DetailField>
      ) : null}
      {secondaryAnswer ? (
        <DetailField label="回答">
          <pre className="flow-event-text">{secondaryAnswer}</pre>
        </DetailField>
      ) : null}

      {route ? (
        <DetailField label="路由">
          <code className="flow-event-route">{route}</code>
        </DetailField>
      ) : null}
      {reason ? (
        <DetailField label="原因">
          <span className="flow-event-reason">{reason}</span>
        </DetailField>
      ) : null}
      {nextGoals.length ? (
        <DetailField label="下一步">
          <DetailList items={nextGoals} />
        </DetailField>
      ) : null}

      {actions.length ? (
        <section className="flow-event-sec flow-event-actions" data-testid="event-actions">
          <div className="flow-event-sec-head">
            <span className="flow-event-sec-title">电脑操作</span>
            <span className="flow-event-sec-meta">{actions.length} 条动作</span>
          </div>
          <CuaActionRows
            actions={actions}
            expandedActions={expandedActions}
            onToggleAction={onToggleAction}
            onOpenImage={(src, alt) => onOpenImage?.(src, alt, alt)}
          />
        </section>
      ) : null}

      {errorText ? (
        <div className="flow-event-error" role="alert">
          <b>错误：</b>
          {errorText}
        </div>
      ) : null}

      {outputExcerpt ? (
        <section className="flow-event-sec">
          <div className="flow-event-sec-head">
            <span className="flow-event-sec-title">输出摘录</span>
          </div>
          <pre className="flow-event-output">{outputExcerpt}</pre>
        </section>
      ) : null}

      {artifacts.length ? (
        <section className="flow-event-sec">
          <div className="flow-event-sec-head">
            <span className="flow-event-sec-title">产物</span>
            <span className="flow-event-sec-meta">{artifacts.length} 个</span>
          </div>
          <ul className="flow-event-bullets">
            {artifacts.map((item, index) => (
              <li key={`${index}-${describeItem(item)}`}>{describeItem(item)}</li>
            ))}
          </ul>
        </section>
      ) : null}

      {evidence.length ? (
        <section className="flow-event-sec">
          <div className="flow-event-sec-head">
            <span className="flow-event-sec-title">证据</span>
            <span className="flow-event-sec-meta">{evidence.length} 条</span>
          </div>
          <ul className="flow-event-bullets">
            {evidence.map((item, index) => (
              <li key={`${index}-${describeItem(item)}`}>{describeItem(item)}</li>
            ))}
          </ul>
        </section>
      ) : null}

      {metrics.length ? (
        <section className="flow-event-sec">
          <div className="flow-event-sec-head">
            <span className="flow-event-sec-title">指标</span>
          </div>
          <dl className="flow-event-metrics">
            {metrics.map(([key, value]) => (
              <div className="flow-event-metric-row" key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </section>
      ) : null}

      {metaRows.length ? (
        <dl className="flow-meta-grid">
          {metaRows.map((row) => (
            <div className="flow-meta-row" data-meta-field={row.field} key={row.field}>
              <dt>{row.field}</dt>
              <dd>
                <code className="flow-meta-val" title={row.display}>{row.display}</code>
                <CopyButton value={row.copy} field={row.field} />
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </div>
  );
}

function FlowEventRow({
  event,
  flowKey,
  index,
  open,
  onToggle,
  expandedActions,
  onToggleAction,
  onOpenImage,
}: {
  event: BubbleFlowEvent;
  flowKey: string;
  index: number;
  open: boolean;
  onToggle: (key: string) => void;
  expandedActions: Set<string>;
  onToggleAction: (key: string) => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
}) {
  const foldKey = flowEventKey(event, flowKey, index);
  const status = str(event.status);
  const eventId = str(event.event_id);
  const eventType = str(event.event_type);
  const rawLabel = str(event.label);
  const label = rawLabel || eventType || eventId || `事件 ${index + 1}`;
  // Unknown event types have label === event_type from the backend: show the
  // raw type once (mono, title) instead of duplicating it as label + type.
  const labelIsRawType = Boolean(eventType) && (!rawLabel || rawLabel === eventType);
  const summary = clip(event.summary, 120);
  const time = eventTimeText(event);
  return (
    <li
      className={"flow-event-row" + (status ? " is-" + statusCssKey(status) : "") + (open ? " open" : "")}
      data-event-id={eventId || undefined}
      data-event-type={eventType || undefined}
    >
      <button
        type="button"
        className="flow-event-head"
        aria-expanded={open}
        title={open ? "收起具体执行" : "展开具体执行"}
        onClick={() => onToggle(foldKey)}
      >
        <span className={"flow-event-status" + (status ? " is-" + statusCssKey(status) : "")}>
          <span className="flow-event-dot" aria-hidden="true" />
          {status ? eventStatusLabel(status) : null}
        </span>
        {labelIsRawType ? (
          <code className="flow-event-type flow-event-type-main" title={eventType}>{eventType}</code>
        ) : (
          <>
            <span className="flow-event-label">{label}</span>
            {eventType ? (
              <code className="flow-event-type" title={eventType}>{eventType}</code>
            ) : null}
          </>
        )}
        {time ? <span className="flow-event-time">{time}</span> : null}
        {time && summary ? <span className="flow-event-sep" aria-hidden="true">·</span> : null}
        {summary ? <span className="flow-event-summary" title={str(event.summary)}>{summary}</span> : null}
        <span className="flow-event-caret" aria-hidden="true">{open ? "▾" : "▸"}</span>
      </button>
      {open ? (
        <EventDetail
          event={event}
          expandedActions={expandedActions}
          onToggleAction={onToggleAction}
          onOpenImage={onOpenImage}
        />
      ) : null}
    </li>
  );
}

function FlowBoxView({
  flow,
  index,
  open,
  onToggle,
  expandedEvents,
  expandedActions,
  onToggleEvent,
  onToggleAction,
  onOpenImage,
}: {
  flow: BubbleFlow;
  index: number;
  open: boolean;
  onToggle: (key: string) => void;
  expandedEvents: Set<string>;
  expandedActions: Set<string>;
  onToggleEvent: (key: string) => void;
  onToggleAction: (key: string) => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
}) {
  const foldKey = flowBoxKey(flow, index);
  const name = flowBoxName(flow);
  const label = flowDisplayLabel(flow);
  const status = str(flow.status);
  const version = flowVersionText(flow.version);
  const time = flowTimeText(flow);
  const count = flowEventCount(flow);
  const events = Array.isArray(flow.events) ? flow.events : [];
  return (
    <section
      className={"flow-box" + (open ? " open" : "")}
      data-flow-name={name}
      data-flow-id={str(flow.flow_id) || undefined}
      data-flow-type={str(flow.flow_type) || undefined}
      data-flow-status={status || undefined}
      data-flow-planned={flow.planned ? "true" : undefined}
    >
      <button
        type="button"
        className="flow-box-head"
        aria-expanded={open}
        title={open ? "收起此 flow" : "展开此 flow"}
        onClick={() => onToggle(foldKey)}
      >
        <code className="flow-box-name" title={name}>{name}</code>
        {label && label !== name ? <span className="flow-box-label">{label}</span> : null}
        {version ? <span className="flow-version" title={`版本 ${version}`}>{version}</span> : null}
        {status ? (
          <span className={"flow-status-pill is-" + statusCssKey(status)}>{flowStatusLabel(status)}</span>
        ) : null}
        {time ? <span className="flow-box-time">{time}</span> : null}
        <span className="flow-box-count">{count} 个事件</span>
        <span className="flow-box-caret" aria-hidden="true">{open ? "▾" : "▸"}</span>
      </button>
      {open ? (
        <div className="flow-box-body">
          {events.length ? (
            <ol className="flow-event-list">
              {events.map((event, eventIndex) => {
                const key = flowEventKey(event, foldKey, eventIndex);
                return (
                  <FlowEventRow
                    key={key}
                    event={event}
                    flowKey={foldKey}
                    index={eventIndex}
                    open={expandedEvents.has(key)}
                    onToggle={onToggleEvent}
                    expandedActions={expandedActions}
                    onToggleAction={onToggleAction}
                    onOpenImage={onOpenImage}
                  />
                );
              })}
            </ol>
          ) : (
            <div className="flow-box-empty">（这个 flow 没有记录事件）</div>
          )}
        </div>
      ) : null}
    </section>
  );
}

export function FlowTrace({
  trace,
  closedFlows,
  expandedEvents,
  expandedActions,
  onToggleFlow,
  onToggleEvent,
  onToggleAction,
  onOpenImage,
}: FlowTraceProps) {
  return (
    <>
      {trace.map((item, index) => {
        if (!item || typeof item !== "object") return null;
        if (item.type === "plan") {
          return <PlanBlockView key={`plan-${index}`} plan={item.plan} />;
        }
        if (item.type === "flow") {
          const key = flowBoxKey(item.flow, index);
          return (
            <FlowBoxView
              key={`flow-${key}-${index}`}
              flow={item.flow}
              index={index}
              open={!closedFlows.has(key)}
              onToggle={onToggleFlow}
              expandedEvents={expandedEvents}
              expandedActions={expandedActions}
              onToggleEvent={onToggleEvent}
              onToggleAction={onToggleAction}
              onOpenImage={onOpenImage}
            />
          );
        }
        return null;
      })}
    </>
  );
}
