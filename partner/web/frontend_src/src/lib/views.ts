// Shared view registry: one source of truth for the "更多" menu and the
// page shell.  Keeping it out of App.tsx lets the chat page and the old-page
// shell both import it without a circular dependency.
export type View =
  | "chat"
  | "projects"
  | "run"
  | "learning"
  | "evolution"
  | "capability"
  | "artifacts"
  | "config";

export interface ViewItem {
  view: View;
  label: string;
  hint: string;
}

export const MORE_ITEMS: ViewItem[] = [
  { view: "projects", label: "项目工作台", hint: "项目列表与当前状态" },
  { view: "run", label: "运行详情", hint: "任务、Event 与产物" },
  { view: "artifacts", label: "产物预览", hint: "报告、图件与证据" },
  { view: "evolution", label: "自进化比较", hint: "版本与分数对比" },
  { view: "config", label: "配置视图", hint: "实例、模型与预算" },
  { view: "capability", label: "能力矩阵", hint: "能力覆盖文档" },
  { view: "learning", label: "学习库", hint: "外部学习来源" },
];

export function viewLabel(view: View): string {
  if (view === "chat") return "对话";
  return MORE_ITEMS.find((item) => item.view === view)?.label || "工作台";
}
