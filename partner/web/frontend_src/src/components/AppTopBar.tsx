// The one and only top bar: product name, model picker, new conversation.
// There is no page navigation any more — the app is a single conversation page.
import { ModelSelect } from "./ModelSelect";
import type { ModelPickerState } from "./ModelSelect";

export function AppTopBar({
  model,
  onNewChat,
  onOpenSidebar,
  onOpenSystem,
}: {
  model: ModelPickerState;
  onNewChat: () => void;
  onOpenSidebar: () => void;
  onOpenSystem: () => void;
}) {
  return (
    <header className="app-topbar">
      <button
        type="button"
        className="topbar-menu"
        aria-label="打开对话列表"
        onClick={onOpenSidebar}
      >
        ☰
      </button>
      <div className="topbar-brand">
        <span className="brand-mark">P</span>
        <span className="topbar-brand-copy">
          <strong>Partner</strong>
          <small>研究工作台</small>
        </span>
      </div>
      <div className="topbar-right">
        <ModelSelect state={model} compact />
        <button
          type="button"
          className="ghost topbar-system"
          onClick={onOpenSystem}
          aria-label="打开系统面板"
          title="系统面板：架构 / 组件 / 契约 / 运行时"
        >
          <span aria-hidden="true">⚙</span> 系统
        </button>
        <button type="button" className="btn-primary" onClick={onNewChat}>
          ＋ 新对话
        </button>
      </div>
    </header>
  );
}
