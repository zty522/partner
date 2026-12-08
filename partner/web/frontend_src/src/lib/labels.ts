// Shared Chinese labels and time/number formatting for the single-page console.

export const WORK_STATE_LABELS: Record<string, string> = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

// current_event_id is a backend stage name such as "execute" or "round_plan".
// Known ones get a Chinese label, unknown ones are shown verbatim.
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

export function formatBytes(size: number | null | undefined): string {
  const value = Number(size);
  if (!Number.isFinite(value) || value <= 0) return "0 B";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(2)} MB`;
}

export function formatElapsed(seconds: number | null | undefined): string {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分 ${String(total % 60).padStart(2, "0")} 秒`;
  const hours = Math.floor(minutes / 60);
  return `${hours} 小时 ${String(minutes % 60).padStart(2, "0")} 分`;
}

export function truncate(text: string | null | undefined, max = 60): string {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  if (!value) return "";
  return value.length > max ? value.slice(0, max) + "…" : value;
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

// The server may send ts as ISO text or an epoch number (seconds or ms).
export function toDate(ts: string | number | null | undefined): Date | null {
  if (ts === null || ts === undefined || ts === "") return null;
  if (typeof ts === "number") {
    const millis = ts < 1e12 ? ts * 1000 : ts;
    const date = new Date(millis);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const value = String(ts).trim();
  if (/^\d+$/.test(value)) {
    const numeric = Number(value);
    const date = new Date(numeric < 1e12 ? numeric * 1000 : numeric);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

// Bubble timestamps: HH:MM:SS.
export function fmtClock(ts: string | number | null | undefined): string {
  const date = toDate(ts);
  if (!date) return "";
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

// Sidebar timestamps: "今天 14:03" / "昨天 14:03" / "12-05" / "2025-12-05".
export function fmtStamp(ts: string | number | null | undefined): string {
  const date = toDate(ts);
  if (!date) return "";
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const clock = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  if (date.getTime() >= startOfToday) return `今天 ${clock}`;
  if (date.getTime() >= startOfToday - 86_400_000) return `昨天 ${clock}`;
  if (date.getFullYear() === now.getFullYear()) {
    return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  }
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}
