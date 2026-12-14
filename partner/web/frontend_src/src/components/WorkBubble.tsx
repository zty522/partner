// A work bubble: the final result and the necessary deliverables are always
// visible; only the flow trajectory (extra.steps) is collapsible.  Running
// cards start with the trace open, finished history starts with it folded.
import { useEffect, useRef, useState } from "react";
import { currentStepLabel, fmtClock, formatBytes, formatElapsed } from "../lib/labels";
import { RichText } from "../lib/rich";
import type { ArtifactRow, ChatItem, WorkInfo, WorkState } from "../lib/turn";

const META: Record<WorkState, { label: string; icon: string }> = {
  running: { label: "运行中", icon: "" },
  completed: { label: "已完成", icon: "✓" },
  failed: { label: "失败", icon: "!" },
  cancelled: { label: "已取消", icon: "⊘" },
};

// The server writes a status line as the first line of a finished bubble
// ("工作已完成（用时 9 分 16 秒）"); the card header already shows status and
// elapsed, so drop the duplicate.  Structured artifacts replace the markdown
// "产物：" tail too.
const STATUS_LINE = /^工作(已)?(完成|失败|取消|执行|开始|正在|准备|排队)/;

function cleanBody(raw: string, artifacts: ArtifactRow[]): string {
  let lines = String(raw || "").split("\n");
  const first = (lines[0] || "").trim();
  if (first && STATUS_LINE.test(first)) lines = lines.slice(1);
  if (artifacts.length > 0) {
    lines = lines.filter(
      (line) =>
        line.trim() !== "产物：" && !/^\s*-\s*\[[^\]]+\]\([^)]*\)\s*$/.test(line),
    );
  }
  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

function stageText(info: WorkInfo): string {
  const event = info.current_event.trim();
  if (!event) return "";
  const label = currentStepLabel(event);
  return label && label !== event ? `${label} · ${event}` : `执行中 · ${event}`;
}

function artifactBadge(artifact: ArtifactRow): string {
  const kind = artifact.kind.toLowerCase();
  const name = artifact.name.toLowerCase();
  if (kind.includes("pdf") || name.endsWith(".pdf")) return "PDF";
  if (kind.includes("markdown") || name.endsWith(".md")) return "MD";
  if (kind.includes("csv") || kind.includes("table") || name.endsWith(".csv")) return "CSV";
  if (kind.includes("json") || name.endsWith(".json")) return "JSON";
  if (kind.includes("fig") || kind.includes("image") || /\.(png|jpe?g|svg|gif)$/.test(name)) {
    return "IMG";
  }
  if (name.endsWith(".txt")) return "TXT";
  return "FILE";
}

function artifactTime(value: number | string | null): string {
  if (value === null || value === undefined || value === "") return "";
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return fmtClock(date.toISOString());
}

export function WorkBubble({ item, onRetry }: { item: ChatItem; onRetry: () => void }) {
  const info = item.work;
  const [traceOpen, setTraceOpen] = useState<boolean>(false);
  const [devOpen, setDevOpen] = useState(false);
  const flowRef = useRef<HTMLOListElement | null>(null);

  const state: WorkState = info?.state || "running";
  const meta = META[state];
  const steps = info?.steps || [];
  const hasRawStepDetail = steps.some((step) => Boolean(step.rawDetail));
  const artifacts = info?.artifacts || [];
  const elapsed = info?.elapsed_seconds ?? null;
  const presentation = info?.presentation;
  const body = info
    ? (presentation?.answer?.trim() || cleanBody(item.text, artifacts))
    : "";
  const findings = presentation?.findings?.trim() || "";
  const sources = presentation?.sources || [];
  const execution = presentation?.execution || null;
  const contextBlocks = presentation?.contextBlocks || [];
  const stage = state === "running" && info
    ? (info.phase_label || stageText(info))
    : "";

  // Keep the newest flow step visible inside its own scroll area.
  useEffect(() => {
    const element = flowRef.current;
    if (!element || !traceOpen) return;
    element.scrollTop = element.scrollHeight;
  }, [traceOpen, steps.length, state]);

  return (
    <div className={"work-card bubble-partner " + state} data-role="partner">
      <button
        type="button"
        className="work-head"
        aria-expanded={traceOpen}
        onClick={() => setTraceOpen((value) => !value)}
        title={traceOpen ? "收起轨迹链" : "展开轨迹链"}
      >
        {state === "running" ? (
          <span className="work-spinner" aria-hidden="true" />
        ) : (
          <span className={"work-state-icon " + state} aria-hidden="true">
            {meta.icon}
          </span>
        )}
        <span className={"work-title " + state}>工作 · {meta.label}</span>
        {stage ? (
          <span className="work-stage" title="当前阶段">
            {stage}
          </span>
        ) : null}
        {elapsed !== null && elapsed > 0 ? (
          <span className="work-elapsed">
            {state === "running" ? "已用 " : "耗时 "}
            {formatElapsed(elapsed)}
          </span>
        ) : null}
        {info?.completed_events ? (
          <span className="work-events">{info.completed_events} 个事件</span>
        ) : null}
        {info?.model ? <span className="work-model">{info.model}</span> : null}
        <span className="work-trace-toggle">{traceOpen ? "收起轨迹" : "轨迹"}</span>
        <span className="work-caret" aria-hidden="true">
          {traceOpen ? "▾" : "▸"}
        </span>
      </button>

        {traceOpen ? (
          <div className="work-trace">
            <div className="work-sec-head">
              <span>过程轨迹</span>
              <span className="work-sec-meta">{steps.length ? `${steps.length} 步` : ""}</span>
              {hasRawStepDetail ? (
                <button
                  type="button"
                  className={"work-dev-toggle" + (devOpen ? " active" : "")}
                  onClick={() => setDevOpen((value) => !value)}
                  title="显示内部事件名（诊断信息），不会启动任何任务"
                >
                  {devOpen ? "收起内部事件" : "内部事件"}
                </button>
              ) : null}
            </div>
            {steps.length ? (
              <ol className="flow-list" ref={flowRef}>
                {steps.map((step, index) => (
                  <li
                    key={`${item.id}-step-${index}`}
                    className={"flow-step" + (step.status ? " " + step.status : "")}
                  >
                    <span className="flow-dot" aria-hidden="true" />
                    <div className="flow-main">
                      <div className="flow-line">
                        {step.label ? <span className="flow-label">{step.label}</span> : null}
                        {step.ts ? <time className="flow-time">{fmtClock(step.ts)}</time> : null}
                      </div>
                      {devOpen && step.rawDetail
                        ? <p className="flow-detail mono">{step.rawDetail}</p>
                        : step.detail
                          ? <p className="flow-detail">{step.detail}</p>
                          : null}
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="work-hint">
                {state === "running"
                  ? "正在执行，还没有可显示的事件…"
                  : "本次运行没有记录 flow 事件。"}
              </p>
            )}
          </div>
        ) : null}

      <div className="work-body">
        {state !== "running" && body ? (
          <div className="work-result-block">
            <RichText text={body} className="work-result" />
          </div>
        ) : null}

        {execution && state !== "running" ? (
          <div className={"work-execution" + (execution.failed_steps ? " has-failures" : "")}>
            <span>来源 {execution.sources}</span>
            <span>产物 {execution.artifacts}</span>
            <span>事件 {execution.events}</span>
            {execution.failed_steps ? <span>失败 {execution.failed_steps}</span> : null}
            <span className={execution.verified ? "is-verified" : "is-unverified"}>
              {execution.verified ? "已核验" : "未通过核验"}
            </span>
          </div>
        ) : null}

        {findings ? (
          <div className="work-findings">
            <div className="work-sec-head">
              <span>主要发现</span>
            </div>
            <RichText text={findings} className="work-result" />
          </div>
        ) : null}

        {contextBlocks.length ? (
          <details className="work-context">
            <summary>任务上下文 · {contextBlocks.length} 项</summary>
            <div className="work-context-list">
              {contextBlocks.map((block, index) => (
                <div className="work-context-item" key={`${block.type}-${index}`}>
                  <span className="work-context-title">{block.title || block.type}</span>
                  <p>{block.text}</p>
                </div>
              ))}
            </div>
          </details>
        ) : null}

        {sources.length ? (
          <div className="work-sources">
            <div className="work-sec-head">
              <span>来源</span>
              <span className="work-sec-meta">{sources.length} 条，可逐条打开</span>
            </div>
            <ul className="source-card-list">
              {sources.map((source, index) => (
                <li key={`${source.url}-${index}`}>
                  <a
                    className="source-card"
                    href={source.url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span className="source-card-title">{source.title || source.url}</span>
                    <span className="source-card-url">{source.url}</span>
                    {source.snippet ? (
                      <span className="source-card-snippet">{source.snippet}</span>
                    ) : null}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {artifacts.length ? (
          <div className="work-artifacts">
            <div className="work-sec-head">
              <span>交付产物</span>
              <span className="work-sec-meta">
                {artifacts.length} 个 · 完整证据可在系统 → 任务图中查看
              </span>
            </div>
            <ul className="artifact-list">
              {artifacts.map((artifact, index) => {
                const key = artifact.artifact_id || `${artifact.name}-${index}`;
                const content = (
                  <>
                    <span className="artifact-icon">{artifactBadge(artifact)}</span>
                    <span className="artifact-name">{artifact.name}</span>
                    {artifact.size_bytes ? (
                      <span className="artifact-size">{formatBytes(artifact.size_bytes)}</span>
                    ) : null}
                    {artifact.created_at ? (
                      <span className="artifact-time">{artifactTime(artifact.created_at)}</span>
                    ) : null}
                    {artifact.verified ? (
                      <span className="artifact-verified">已验证</span>
                    ) : null}
                    <span className="artifact-dl">下载</span>
                  </>
                );
                return (
                  <li key={key}>
                    {artifact.download_url ? (
                      <a
                        className="artifact-row"
                        href={artifact.download_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {content}
                      </a>
                    ) : (
                      <span className="artifact-row is-static">{content}</span>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}


        {state !== "running" && !body && !artifacts.length ? (
          <p className="work-hint">这次工作没有返回文字结果或交付产物。</p>
        ) : null}

        {state === "failed" ? (
          <div className="work-actions">
            <button type="button" className="ghost" onClick={onRetry}>
              重试
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}
