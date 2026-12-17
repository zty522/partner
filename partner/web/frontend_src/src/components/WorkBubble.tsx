// Unified assistant bubble: the ONLY assistant bubble component.
//
// 2026-12-17: "计划 + Flow 框 + 事件" — one foldable format for every flow.
//   header (unified, no flow-kind label; status/model/elapsed/counts/caret)
//   -> process fold [plan blocks -> flow boxes (expanded by default) -> event
//      rows (collapsed by default) -> 具体执行 detail with nested CUA action
//      rows (collapsed by default) -> audit events at the bottom]
//   -> final text -> non-CUA images -> artifacts -> errors/retry.
// 2026-12-17: CUA screenshots now render in the bubble body image grid too
//   (labelled 截图) and are also listed as downloadable attachments.
// Terminal bubbles (done/error/cancelled) start folded; running start open.
// Expansion is kept across 2s polls by key: flow_id, event_id, action_id.
import { useEffect, useMemo, useRef, useState } from "react";
import { currentStepLabel, fmtClock, formatBytes, formatElapsed } from "../lib/labels";
import { RichText } from "../lib/rich";
import { copyToClipboard } from "../lib/clipboard";
import { cleanBubbleText } from "../lib/turn";
import { resolveBubbleTrace, traceCounts, traceSummaryText } from "../lib/trace";
import type { BubbleView } from "../lib/turn";
import type { CuaEvent } from "../lib/api";
import { CuaEvents } from "./CuaActivity";
import { FlowTrace } from "./FlowTrace";

export interface CuaRuntime {
  events?: CuaEvent[];
  serverOffset?: number;
  deciding?: Record<string, boolean>;
  error?: string;
  onDecide?: (actionId: string, allow: boolean, reason: string) => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
}

export interface WorkBubbleProps {
  bubble: BubbleView;
  onRetry?: () => void;
  onOpenImage?: (src: string, alt: string, name?: string) => void;
  cua?: CuaRuntime;
}

const STATE_LABEL: Record<string, string> = {
  running: "运行中",
  done: "已完成",
  error: "失败",
  cancelled: "已取消",
};

const STATE_ICON: Record<string, string> = {
  running: "",
  done: "✓",
  error: "!",
  cancelled: "⊘",
};

function artifactBadge(artifact: BubbleView["artifacts"][number]): string {
  const kind = String(artifact.kind || "").toLowerCase();
  const name = String(artifact.name || "").toLowerCase();
  if (kind.includes("pdf") || name.endsWith(".pdf")) return "PDF";
  if (kind.includes("markdown") || name.endsWith(".md")) return "MD";
  if (kind.includes("csv") || kind.includes("table") || name.endsWith(".csv")) return "CSV";
  if (kind.includes("json") || name.endsWith(".json")) return "JSON";
  if (kind.includes("fig") || kind.includes("image") || /\.(png|jpe?g|svg|gif|webp)$/.test(name)) return "IMG";
  if (name.endsWith(".txt")) return "TXT";
  return "FILE";
}

function isImageArtifact(artifact: BubbleView["artifacts"][number]): boolean {
  const kind = String(artifact.kind || "").toLowerCase();
  return kind.includes("image") || /\.(png|jpe?g|svg|gif|webp)$/i.test(String(artifact.name || ""));
}

function artifactTime(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "";
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return fmtClock(date.toISOString());
}

function stageText(bubble: BubbleView): string {
  if (bubble.status !== "running") return "";
  const current = String(bubble.progress?.current_event_id || "").trim();
  const phase = String(bubble.progress?.phase_label || "").trim();
  if (phase) return phase;
  if (!current) return "";
  const label = currentStepLabel(current);
  return label && label !== current ? `${label} · ${current}` : `执行中 · ${current}`;
}

export function WorkBubble({ bubble, onRetry, onOpenImage, cua }: WorkBubbleProps) {
  const flow = bubble.flow_type;
  const direct = flow === "direct";
  const artifacts = bubble.artifacts || [];
  const images = bubble.images || [];
  const attachments = bubble.attachments || [];
  const cuaData = bubble.cua;
  const cuaApprovals = cuaData?.approvals || [];
  const cuaEvents = cua?.events || [];
  const cuaPending = Boolean(cuaApprovals.length);
  const trace = useMemo(() => resolveBubbleTrace(bubble), [bubble]);
  const counts = traceCounts(trace);
  const countsText = traceSummaryText(counts);
  const hasTraceContent =
    trace.length > 0 || cuaEvents.length > 0 || (flow === "computer_use" && Boolean(cua?.error));
  const [traceOpen, setTraceOpen] = useState<boolean>(() => bubble.status === "running");
  // Flow boxes default expanded: only explicitly closed flow_id keys live here.
  const [closedFlows, setClosedFlows] = useState<Set<string>>(() => new Set());
  // Event rows and CUA action rows default collapsed.
  const [expandedEvents, setExpandedEvents] = useState<Set<string>>(() => new Set());
  const [expandedActions, setExpandedActions] = useState<Set<string>>(() => new Set());
  const [copiedArtifact, setCopiedArtifact] = useState<string>("");
  // Once the user toggles the bubble fold manually, status transitions must not
  // override their choice.  Without a manual toggle: running = open, terminal =
  // folded (history and just-finished bubbles both start folded).
  const manualTraceRef = useRef(false);

  useEffect(() => {
    if (manualTraceRef.current) return;
    // running -> open; done / error / cancelled (history or just finished) -> folded.
    setTraceOpen(bubble.status === "running");
  }, [bubble.status]);

  const toggleSet = (
    setter: (updater: (prev: Set<string>) => Set<string>) => void,
    key: string,
  ) => {
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleFlow = (key: string) => toggleSet(setClosedFlows, key);
  const toggleEvent = (key: string) => toggleSet(setExpandedEvents, key);
  const toggleAction = (key: string) => toggleSet(setExpandedActions, key);

  const state = STATE_LABEL[bubble.status] || bubble.status;
  const icon = STATE_ICON[bubble.status] || "";
  const body = cleanBubbleText(bubble.final_text || "", artifacts);
  const elapsed = bubble.elapsed;
  const stage = stageText(bubble);
  const hasMeta =
    Boolean(bubble.model) || (elapsed !== null && elapsed > 0) || Boolean(countsText);
  // 2026-12-17: CUA screenshots are part of the message: show them in the body
  // grid (labelled 截图) AND as downloadable attachments (bubble.attachments).
  const bodyImages = images;

  const copyArtifact = async (artifact: BubbleView["artifacts"][number]) => {
    const value = artifact.url || artifact.name;
    if (!value) return;
    await copyToClipboard(value);
    setCopiedArtifact(artifact.name || artifact.url || "");
    window.setTimeout(() => setCopiedArtifact(""), 1600);
  };

  return (
    <div
      className={`work-card flow-card flow-${flow} bubble-partner ${bubble.status}`}
      data-role="partner"
      data-flow={flow}
      data-bubble-id={bubble.message_id}
      data-status={bubble.status}
    >
      <button
        type="button"
        className="work-head flow-head"
        aria-expanded={hasTraceContent ? traceOpen : undefined}
        onClick={() => {
          if (!hasTraceContent) return;
          manualTraceRef.current = true;
          setTraceOpen((value) => !value);
        }}
        title={hasTraceContent ? (traceOpen ? "收起过程" : "展开过程") : state}
      >
        {bubble.status === "running" ? (
          <span className="work-spinner" aria-hidden="true" />
        ) : (
          <span className={`work-state-icon ${bubble.status}`} aria-hidden="true">{icon}</span>
        )}
        <span className={`flow-state flow-state-${bubble.status}`}>{state}</span>
        {stage ? <span className="work-stage" title="当前阶段">{stage}</span> : null}
        {hasMeta ? (
          <span className="work-head-meta">
            {bubble.model ? <span className="work-model">{bubble.model}</span> : null}
            {elapsed !== null && elapsed > 0 ? (
              <span className="work-elapsed">
                {bubble.status === "running" ? "已用 " : "耗时 "}
                {formatElapsed(elapsed)}
              </span>
            ) : null}
            {countsText ? <span className="work-events">{countsText}</span> : null}
          </span>
        ) : null}
        {hasTraceContent ? (
          <span className="work-caret" aria-hidden="true">{traceOpen ? "▾" : "▸"}</span>
        ) : null}
      </button>

      {/* Pending approvals live in ApprovalDock above the composer (not in the bubble). */}

      {hasTraceContent && traceOpen ? (
        <div className="work-trace flow-trace">
          {trace.length ? (
            <FlowTrace
              trace={trace}
              closedFlows={closedFlows}
              expandedEvents={expandedEvents}
              expandedActions={expandedActions}
              onToggleFlow={toggleFlow}
              onToggleEvent={toggleEvent}
              onToggleAction={toggleAction}
              onOpenImage={onOpenImage}
            />
          ) : null}

          {flow === "computer_use" && cua?.error ? (
            <div className="flow-cua flow-cua-error">
              <div className="cua-error" role="alert">电脑操作状态读取失败：{cua.error}</div>
            </div>
          ) : null}

          {/* Audit/technical events stay at the bottom of the trace. */}
          {cuaEvents.length ? <CuaEvents events={cuaEvents} /> : null}
        </div>
      ) : null}

      <div className="work-body flow-body">
        {body ? (
          <div className="work-result-block">
            <RichText text={body} className="work-result" />
          </div>
        ) : null}

        {bubble.error && bubble.status === "error" ? (
          <div className="work-error flow-error" role="alert">执行失败：{bubble.error}</div>
        ) : null}

        {bubble.status === "running" && !body && !hasTraceContent ? (
          <div className="bubble-thinking flow-thinking">
            <span className="thinking-dots" aria-hidden="true"><i /><i /><i /></span>
            {direct ? "正在回复…" : "正在执行…"}
          </div>
        ) : null}

        {bubble.status === "running" && cuaPending ? (
          <p className="work-hint flow-hint">等待审批后继续操作电脑。</p>
        ) : null}

        {bodyImages.length ? (
          <div className="work-images flow-images">
            <div className="work-sec-head">
              <span>图片 / 截图</span>
              <span className="work-sec-meta">{bodyImages.length} 张 · 点开可查看/复制/下载</span>
            </div>
            <div className="bubble-image-grid">
              {bodyImages.map((image, index) => (
                <button
                  key={`${image.url}-${index}`}
                  type="button"
                  className="bubble-image-thumb"
                  title={`点开查看 ${image.name || "图片"}`}
                  aria-label={`点开查看 ${image.name || "图片"}`}
                  onClick={() => onOpenImage?.(image.url, image.name || "图片", image.name || "图片")}
                >
                  <img src={image.url} alt={image.name || "图片"} loading="lazy" />
                  <span className="bubble-image-src">
                    {image.source === "cua" ? "截图" : image.source === "artifact" ? "产物" : "附件"}
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {attachments.length ? (
          <div className="work-attachments flow-attachments" data-testid="work-attachments">
            <div className="work-sec-head">
              <span>附件</span>
              <span className="work-sec-meta">{attachments.length} 个 · 可下载</span>
            </div>
            <div className="attach-list">
              {attachments.map((file, index) => (
                <div className="attach-row" key={`${file.url}-${index}`}>
                  <a
                    className="attach-file"
                    href={file.url}
                    download={file.name}
                    target="_blank"
                    rel="noreferrer"
                    title={`下载 ${file.name}`}
                  >
                    <span aria-hidden="true">📎</span>
                    <span className="attach-file-name">{file.name}</span>
                    <span className="attach-file-size">{formatBytes(file.size || 0)}</span>
                  </a>
                  {file.is_image && onOpenImage ? (
                    <button
                      type="button"
                      className="artifact-copy"
                      title={`查看 ${file.name}`}
                      onClick={() => onOpenImage(file.url, file.name, file.name)}
                    >
                      查看
                    </button>
                  ) : null}
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {artifacts.length ? (
          <div className="work-artifacts flow-artifacts">
            <div className="work-sec-head">
              <span>交付产物</span>
              <span className="work-sec-meta">{artifacts.length} 个</span>
            </div>
            <ul className="artifact-list">
              {artifacts.map((artifact, index) => {
                const key = artifact.artifact_id || `${artifact.name}-${index}`;
                const previewUrl = isImageArtifact(artifact) ? artifact.url : "";
                return (
                  <li key={key}>
                    <div className="artifact-row">
                      <span className="artifact-icon">{artifactBadge(artifact)}</span>
                      <span className="artifact-name" title={artifact.name}>{artifact.name}</span>
                      {artifact.size_bytes ? (
                        <span className="artifact-size">{formatBytes(artifact.size_bytes)}</span>
                      ) : null}
                      {artifact.created_at ? (
                        <span className="artifact-time">{artifactTime(artifact.created_at)}</span>
                      ) : null}
                      {artifact.verified ? <span className="artifact-verified">已验证</span> : null}
                      <span className="artifact-actions">
                        {previewUrl && onOpenImage ? (
                          <button
                            type="button"
                            className="artifact-copy"
                            title="查看图片"
                            onClick={() => onOpenImage(previewUrl, artifact.name, artifact.name)}
                          >
                            查看
                          </button>
                        ) : null}
                        {artifact.url ? (
                          <>
                            <button
                              type="button"
                              className="artifact-copy"
                              title="复制产物链接"
                              onClick={() => void copyArtifact(artifact)}
                            >
                              {copiedArtifact === artifact.name ? "已复制" : "复制链接"}
                            </button>
                            <a
                              className="artifact-dl"
                              href={artifact.url}
                              download={artifact.name}
                              target="_blank"
                              rel="noreferrer"
                            >
                              下载
                            </a>
                          </>
                        ) : null}
                      </span>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}

        {bubble.status !== "running" && !body && !artifacts.length && !bubble.error ? (
          <p className="work-hint">这次没有返回文字结果或交付产物。</p>
        ) : null}

        {bubble.status === "error" && onRetry ? (
          <div className="work-actions">
            <button type="button" className="ghost" onClick={onRetry}>重试</button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** Alias for callers/tests that use the unified component name. */
export const Bubble = WorkBubble;
