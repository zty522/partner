import { useEffect, useRef, useState } from "react";
import { ProjectList } from "./pages/ProjectList";
import { RunConsole } from "./pages/RunConsole";
import { LearningLibrary } from "./pages/LearningLibrary";
import { EvolutionCompare } from "./pages/EvolutionCompare";
import { CapabilityMatrix } from "./pages/CapabilityMatrix";
import { ArtifactList } from "./pages/ArtifactList";
import { ConfigViewPage } from "./pages/ConfigView";
import { Chat } from "./pages/Chat";
import { TopBar } from "./components/TopBar";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { api } from "./lib/api";

type View =
  | "chat"
  | "projects"
  | "run"
  | "learning"
  | "evolution"
  | "capability"
  | "artifacts"
  | "config";

const MORE_ITEMS: { view: View; label: string; hint: string }[] = [
  { view: "projects", label: "项目工作台", hint: "项目列表与新建" },
  { view: "run", label: "运行详情", hint: "会话与任务" },
  { view: "artifacts", label: "产物预览", hint: "生成的文件" },
  { view: "evolution", label: "自进化比较", hint: "版本对比" },
  { view: "config", label: "配置视图", hint: "运行时配置" },
  { view: "capability", label: "能力矩阵", hint: "能力覆盖" },
  { view: "learning", label: "学习库", hint: "学习来源" },
];

function MoreMenu({ view, onSelect }: { view: View; onSelect: (next: View) => void }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (event: MouseEvent) => {
      if (!wrapRef.current) return;
      if (!wrapRef.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const current = MORE_ITEMS.find((item) => item.view === view);
  return (
    <div className="more-menu" ref={wrapRef}>
      <button
        type="button"
        className={"ghost more-menu-trigger" + (open ? " open" : "")}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {current ? current.label : "更多"} <span className="caret">▾</span>
      </button>
      {open && (
        <div className="more-menu-panel" role="menu">
          <button
            type="button"
            role="menuitem"
            className={"more-menu-item" + (view === "chat" ? " active" : "")}
            onClick={() => {
              setOpen(false);
              onSelect("chat");
            }}
          >
            <strong>回到聊天</strong>
            <span>继续和 Partner 对话</span>
          </button>
          <div className="more-menu-sep" />
          {MORE_ITEMS.map((item) => (
            <button
              key={item.view}
              type="button"
              role="menuitem"
              className={"more-menu-item" + (view === item.view ? " active" : "")}
              onClick={() => {
                setOpen(false);
                onSelect(item.view);
              }}
            >
              <strong>{item.label}</strong>
              <span>{item.hint}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function App() {
  const deepLinkJob = new URLSearchParams(window.location.search).get("job") || "";
  const [view, setView] = useState<View>(deepLinkJob ? "run" : "chat");
  const [auth, setAuth] = useState<{ csrf?: string; subject?: any } | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .session()
      .then((r) => {
        if (!cancelled) setAuth({ csrf: r.csrf_token, subject: r.subject });
      })
      .catch(() => {
        if (!cancelled) setAuth(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <ErrorBoundary>
      <TopBar auth={auth} onLogin={setAuth}>
        <MoreMenu view={view} onSelect={setView} />
      </TopBar>
      <main className={view === "chat" ? "main-chat" : "main-page"}>
        {view === "chat" && <Chat csrf={auth?.csrf} />}
        {view === "projects" && <ProjectList />}
        {view === "run" && (
          <RunConsole csrf={auth?.csrf} subject={auth?.subject} initialJobId={deepLinkJob} />
        )}
        {view === "learning" && <LearningLibrary />}
        {view === "evolution" && <EvolutionCompare />}
        {view === "artifacts" && <ArtifactList />}
        {view === "capability" && <CapabilityMatrix />}
        {view === "config" && <ConfigViewPage />}
      </main>
    </ErrorBoundary>
  );
}
