import { useCallback, useEffect, useState } from "react";
import { Chat } from "./pages/Chat";
import { Manage } from "./pages/Manage";
import { AuthState, LoginScreen, TopBar } from "./components/TopBar";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { api } from "./lib/api";
import type { View } from "./lib/views";

export function App() {
  const [view, setView] = useState<View>("chat");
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
          <button type="button" className="ghost" onClick={() => navigate("chat")}>
            ← 返回对话
          </button>
        </TopBar>
        <main className="page-main">
          <div className="page-head">
            <h1>管理</h1>
            <span className="muted">服务状态 / 最近工作 / 产物 / 项目</span>
          </div>
          <Manage />
        </main>
      </div>
    </ErrorBoundary>
  );
}
