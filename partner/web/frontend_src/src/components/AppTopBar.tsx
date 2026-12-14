import { FontSizeControl } from "./FontSizeControl";
import { ThemeControl } from "./ThemeControl";

// The one and only top bar: product identity, backend status entry, new chat.
// Model selection lives in the composer only — never in two places at once.
export function AppTopBar({
  onNewChat,
  onOpenSidebar,
  onOpenSystem,
  onOpenEvolution,
}: {
  onNewChat: () => void;
  onOpenSidebar: () => void;
  onOpenSystem: () => void;
  onOpenEvolution: () => void;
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
        <span className="brand-mark" aria-hidden="true">
          <span className="brand-logo" role="img" aria-label="Partner" />
        </span>
        <span className="topbar-brand-copy">
          <strong>Partner</strong>
          <small>可自进化的智能体工作台</small>
        </span>
      </div>
      <div className="topbar-right">
        <ThemeControl />
        <FontSizeControl />
        <button
          type="button"
          className="ghost topbar-evolution"
          onClick={onOpenEvolution}
          aria-label="打开进化控制台"
          title="进化控制台：后台自进化状态 / 候选 / 已应用变更 / 知识"
        >
          <span aria-hidden="true">◎</span> 进化
        </button>
        <button
          type="button"
          className="ghost topbar-system"
          onClick={onOpenSystem}
          aria-label="打开系统与运行详情"
          title="系统与运行详情：架构 / 组件 / 契约 / 任务图"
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
