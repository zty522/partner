// Shared Chinese labels for job status / current step / timeline events.
// Used by both the chat "工作" card and the 管理 page so the two never drift.

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  waiting: "等待中",
  assigned: "已分配",
  dispatched: "已派发",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  paused: "已暂停",
};

export function jobStatusLabel(status: string | null | undefined): string {
  const key = String(status || "").trim();
  return JOB_STATUS_LABELS[key] || key || "处理中";
}

// current_event_id is a backend stage name such as "round_plan" or
// "promote"; map the known ones to Chinese and show anything else verbatim.
export const CURRENT_STEP_LABELS: Record<string, string> = {
  collect: "收集信息",
  collecting: "收集信息",
  gather: "收集信息",
  analyze: "分析中",
  analysis: "分析中",
  plan: "制定计划",
  planning: "制定计划",
  round_plan: "规划本轮工作",
  research: "调研中",
  execute: "执行中",
  executing: "执行中",
  experiment: "实验执行中",
  evaluate: "评估中",
  evaluation: "评估中",
  report: "撰写报告",
  review: "复核中",
  promote: "整理交付",
  delivery: "交付中",
  deliver: "交付中",
  learn: "学习中",
  learning: "学习中",
  improve: "改进中",
  self_improve: "自我改进中",
  settle: "收尾中",
};

export function currentStepLabel(value: string | null | undefined): string {
  const key = String(value || "").trim();
  if (!key) return "";
  return CURRENT_STEP_LABELS[key] || key;
}

// Timeline `kind` values come straight from ApplicationService._save plus
// the queue protocol; translate the common ones and pass others through.
export const TIMELINE_KIND_LABELS: Record<string, string> = {
  create: "创建",
  save: "保存",
  dispatch: "派发",
  claim: "认领",
  assign: "分配",
  heartbeat: "心跳",
  update: "更新",
  complete: "完成",
  completed: "完成",
  fail: "失败",
  failed: "失败",
  cancel: "取消",
  cancelled: "取消",
  promote: "提升",
  retry: "重试",
  requeue: "重新排队",
  recover: "恢复",
  release: "释放",
  ack: "确认",
};

export function timelineKindLabel(kind: string | null | undefined): string {
  const key = String(kind || "").trim();
  if (!key) return "事件";
  return TIMELINE_KIND_LABELS[key] || key;
}

export function formatBytes(size: number | null | undefined): string {
  const value = Number(size);
  if (!Number.isFinite(value) || value <= 0) return "0 B";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(2)} MB`;
}

export function truncate(text: string | null | undefined, max = 60): string {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  if (!value) return "";
  return value.length > max ? value.slice(0, max) + "…" : value;
}

export function formatElapsed(seconds: number | null | undefined): string {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分 ${String(total % 60).padStart(2, "0")} 秒`;
  const hours = Math.floor(minutes / 60);
  return `${hours} 小时 ${String(minutes % 60).padStart(2, "0")} 分`;
}

export function modeLabel(mode: string | null | undefined): string {
  const key = String(mode || "").trim();
  if (!key) return "—";
  if (key === "project_iteration") return "项目迭代";
  if (key === "self_improvement") return "自我改进";
  return key;
}
