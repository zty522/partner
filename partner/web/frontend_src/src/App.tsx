import { useCallback, useEffect, useMemo, useState } from "react";
import { Chat } from "./pages/Chat";
import { ProjectList } from "./pages/ProjectList";
import { RunConsole } from "./pages/RunConsole";
import { LearningLibrary } from "./pages/LearningLibrary";
import { EvolutionCompare } from "./pages/EvolutionCompare";
import { CapabilityMatrix } from "./pages/CapabilityMatrix";
import { ArtifactList } from "./pages/ArtifactList";
import { ConfigViewPage } from "./pages/ConfigView";
import { AuthState, LoginScreen, TopBar } from "./components/TopBar";
import { MoreMenu } from "./components/MoreMenu";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { api } from "./lib/api";
import { View, viewLabel } from "./lib/views";

function PageBody({ view, csrf, subject, initialJobId }: {
  view: View;
  csrf?: string;
  subject?: AuthState["subject"];
  initialJobId: string;
}) {
  switch (view) {
    case "projects":
      return <ProjectList />;
    case "run":
      return <RunConsole csrf={csrf} subject={subject} initialJobId={initialJobId} />;
    case "learning":
      return <LearningLibrary />;
    case "evolution":
      return <EvolutionCompare />;
    case "artifacts":
      return <ArtifactList />;
    case "capability":
      return <CapabilityMatrix />;
    case "config":
      return <ConfigViewPage />;
    default:
      return null;
  }
}

export function App() {
  const deepLinkJob = useMemo(() => new URLSearchParams(window.location.search).get("job") || "", []);
  const [view, setView] = useState<View>(deepLinkJob ? "run" : "chat");
  const [auth, setAuth] = useState<AuthState | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .session()
      .then((result) => {
        if (!cancelled) setAuth({ csrf: result.csrf_token, subject: result.subject });
      })
      .catch(() => {
        if (!cancelled) setAuth({});
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const navigate = useCallback((next: View) => {
    setView(next);
    if (next === "run") return;
    const url = new URL(window.location.href);
    if (url.searchParams.has("job")) {
      url.searchParams.delete("job");
      window.history.replaceState({}, "", url.toString());
    }
  }, []);

  if (!auth) {
    return (
      <div className="auth-screen">
        <p className="muted">正在连接 Partner…</p>
      </div>
    );
  }

  if (!auth.csrf) return <LoginScreen onLogin={setAuth} />;

  if (view === "chat") {
    return (
      <ErrorBoundary>
        <Chat csrf={auth.csrf} onNavigate={navigate} />
      </ErrorBoundary>
    );
  }

  return (
    <ErrorBoundary>
      <div className="page-shell">
        <TopBar auth={auth}>
          <MoreMenu current={view} onSelect={navigate} />
        </TopBar>
        <main className="page-main">
          <div className="page-head">
            <button type="button" className="btn-back" onClick={() => navigate("chat")}>
              ← 返回聊天
            </button>
            <h1>{viewLabel(view)}</h1>
          </div>
          <PageBody view={view} csrf={auth.csrf} subject={auth.subject} initialJobId={deepLinkJob} />
        </main>
      </div>
    </ErrorBoundary>
  );
}
