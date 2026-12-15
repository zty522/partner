// Unified assistant bubble: the ONLY assistant bubble component.
//
// It consumes a projected BubbleView (schema_version=1) and renders direct /
// iteration / computer_use / guard flow types through one layout:
//   flow header -> collapsible steps -> CUA trace (approvals/actions/screenshots)
//   -> final text -> images -> artifacts.
// It never reads legacy extra.kind / extra.cua / extra.steps branches.
import { useEffect, useState } from "react";
import { currentStepLabel, fmtClock, formatBytes, formatElapsed } from "../lib/labels";
import { RichText } from "../lib/rich";
import { FLOW_LABELS, cleanBubbleText, flowLabel } from "../lib/turn";
import type { BubbleView } from "../lib/turn";
import type { CuaEvent } from "../lib/api";
import { CuaTrace } from "./CuaActivity";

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

async function copyToClipboard(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const area = document.createElement("textarea");
    area.value = value;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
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
  const steps = bubble.steps || [];
  const artifacts = bubble.artifacts || [];
  const images = bubble.images || [];
  const cuaData = bubble.cua;
  const hasCua = Boolean(
    cuaData && ((cuaData.actions && cuaData.actions.length) || (cuaData.approvals && cuaData.approvals.length)),
  );
  const cuaPending = Boolean(cuaData?.approvals?.length);
  const [traceOpen, setTraceOpen] = useState<boolean>(
    bubble.status === "running" && !direct,
  );
  const [copiedArtifact, setCopiedArtifact] = useState<string>("");

  // A newly arriving approval/action while running should reveal the trace.
  useEffect(() => {
    if (bubble.status === "running" && (hasCua || cuaPending)) setTraceOpen(true);
  }, [bubble.status, hasCua, cuaPending]);

  useEffect(() => {
    if (bubble.status === "running") setTraceOpen(!direct);
  }, [bubble.status, direct]);

  const state = STATE_LABEL[bubble.status] || bubble.status;
  const icon = STATE_ICON[bubble.status] || "";
  const body = cleanBubbleText(bubble.final_text || "", artifacts);
  const showHeaderState = !direct || bubble.status !== "done";
  const elapsed = bubble.elapsed;
  const events = bubble.progress?.completed_events || 0;
  const stage = stageText(bubble);
  const hasSteps = steps.length > 0;
  const label = flowLabel(flow);
  const showTitle = !direct && bubble.title && bubble.title !== label && bubble.title !== FLOW_LABELS[flow];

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
        aria-expanded={hasSteps ? traceOpen : undefined}
        onClick={() => {
          if (hasSteps) setTraceOpen((value) => !value);
        }}
        title={hasSteps ? (traceOpen ? "收起过程" : "展开过程") : label}
      >
        {bubble.status === "running" ? (
          <span className="work-spinner" aria-hidden="true" />
        ) : (
          <span className={`work-state-icon ${bubble.status}`} aria-hidden="true">{icon}</span>
        )}
        <span className="flow-label">{label}</span>
        {showHeaderState ? (
          <>
            <span className="flow-sep" aria-hidden="true">·</span>
            <span className={`flow-state flow-state-${bubble.status}`}>{state}</span>
          </>
        ) : null}
        {showTitle ? (
          <span className="flow-title" title={bubble.title}>{bubble.title}</span>
        ) : null}
        {stage ? <span className="work-stage" title="当前阶段">{stage}</span> : null}
        {bubble.model ? <span className="work-model">{bubble.model}</span> : null}
        {!direct && elapsed !== null && elapsed > 0 ? (
          <span className="work-elapsed">
            {bubble.status === "running" ? "已用 " : "耗时 "}
            {formatElapsed(elapsed)}
          </span>
        ) : null}
        {!direct && events ? <span className="work-events">{events} 个事件</span> : null}
        {hasSteps ? (
          <span className="work-caret" aria-hidden="true">{traceOpen ? "▾" : "▸"}</span>
        ) : null}
      </button>

      {hasSteps && traceOpen ? (
        <div className="work-trace flow-trace">
          <div className="work-sec-head">
            <span>{direct ? "过程" : "过程轨迹"}</span>
            <span className="work-sec-meta">{steps.length} 步</span>
          </div>
          <ol className="flow-list">
            {steps.map((step, index) => (
              <li
                key={`${bubble.message_id}-step-${index}`}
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
        </div>
      ) : null}

      {!hasCua && cua?.error && flow === "computer_use" ? (
        <div className="flow-cua">
          <div className="cua-error" role="alert">电脑操作状态读取失败：{cua.error}</div>
        </div>
      ) : null}

      {hasCua && cuaData ? (
        <div className="flow-cua">
          <CuaTrace
            embedded
            actions={cuaData.actions || []}
            approvals={cuaData.approvals || []}
            events={cua?.events || []}
            serverOffset={cua?.serverOffset || 0}
            busy={cua?.deciding || {}}
            error={cua?.error || ""}
            pending={bubble.status === "running"}
            onDecide={cua?.onDecide}
            onOpenImage={(src, alt) => onOpenImage?.(src, alt, alt)}
          />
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

        {bubble.status === "running" && !body && !hasCua && !hasSteps ? (
          <div className="bubble-thinking flow-thinking">
            <span className="thinking-dots" aria-hidden="true"><i /><i /><i /></span>
            {direct ? "正在回复…" : "正在执行…"}
          </div>
        ) : null}

        {bubble.status === "running" && !body && hasCua && cuaPending ? (
          <p className="work-hint flow-hint">等待审批后继续操作电脑。</p>
        ) : null}

        {images.length ? (
          <div className="work-images flow-images">
            <div className="work-sec-head">
              <span>图片 / 截图</span>
              <span className="work-sec-meta">{images.length} 张 · 点开可查看/复制/下载</span>
            </div>
            <div className="bubble-image-grid">
              {images.map((image, index) => (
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
