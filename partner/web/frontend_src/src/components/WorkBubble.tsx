// A collapsible work bubble: the whole flow trajectory (extra.steps) lives
// inside one card, together with the final result text and artifact downloads.
// Running cards start expanded, finished history starts collapsed; the open
// flag is initialised once per mounted message so polling can never collapse a
// card the user is watching.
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

export function WorkBubble({ item, onRetry }: { item: ChatItem; onRetry: () => void }) {
  const info = item.work;
  const [open, setOpen] = useState<boolean>(() => {
    const state = info?.state;
    return state !== "completed" && state !== "cancelled";
  });
  const flowRef = useRef<HTMLOListElement | null>(null);

  const state: WorkState = info?.state || "running";
  const meta = META[state];
  const steps = info?.steps || [];
  const artifacts = info?.artifacts || [];
  const elapsed = info?.elapsed_seconds ?? null;
  const body = info ? cleanBody(item.text, artifacts) : "";
  const stage = state === "running" && info ? stageText(info) : "";

  // Keep the newest flow step visible inside the list itself; the list has its
  // own scroll area, so new steps never move the page.
  useEffect(() => {
    const element = flowRef.current;
    if (!element || !open) return;
    element.scrollTop = element.scrollHeight;
  }, [open, steps.length, state]);

  return (
    <div className={"work-card " + state}>
      <button
        type="button"
        className="work-head"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        title={open ? "收起工作详情" : "展开工作详情"}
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
        <span className="work-caret" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
      </button>

      {open ? (
        <div className="work-body">
          <div className="work-sec">
            <div className="work-sec-head">
              <span>Flow 轨迹</span>
              <span className="work-sec-meta">{steps.length ? `${steps.length} 步` : ""}</span>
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
                      {step.detail ? <p className="flow-detail">{step.detail}</p> : null}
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

          {state !== "running" && body ? (
            <div className="work-sec">
              <div className="work-sec-head">
                <span>结果</span>
              </div>
              <RichText text={body} className="work-result" />
            </div>
          ) : null}

          {artifacts.length ? (
            <div className="work-sec">
              <div className="work-sec-head">
                <span>产物</span>
                <span className="work-sec-meta">{artifacts.length}</span>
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
            <p className="work-hint">这次工作没有返回文字结果或产物。</p>
          ) : null}

          {state === "failed" ? (
            <div className="work-actions">
              <button type="button" className="ghost" onClick={onRetry}>
                重试
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
