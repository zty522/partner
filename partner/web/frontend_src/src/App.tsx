// Single entry point. There is no router any more: the whole app is one page
// (conversation). Auth is a session cookie + CSRF token; when the session is
// missing we show the token form instead of navigating anywhere.
import { useEffect, useState } from "react";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { LoginScreen } from "./components/LoginScreen";
import type { AuthState } from "./components/LoginScreen";
import { Shell } from "./components/Shell";
import { api } from "./lib/api";

const DOC_TITLE = "Partner · 对话";

export function App() {
  const [auth, setAuth] = useState<AuthState | null>(null);
  const [bootError, setBootError] = useState("");

  useEffect(() => {
    document.title = DOC_TITLE;
    let cancelled = false;
    api
      .session()
      .then((session) => {
        if (cancelled) return;
        setAuth({
          csrf: session.csrf_token,
          subject: session.subject,
          backend: session.backend,
        });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setBootError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (bootError) {
    return (
      <div className="boot">
        <div className="boot-card">
          <h1>无法连接 Partner</h1>
          <p>读取会话失败：{bootError}</p>
          <button type="button" className="btn-primary" onClick={() => window.location.reload()}>
            重新加载
          </button>
        </div>
      </div>
    );
  }

  if (!auth) {
    return (
      <div className="boot">
        <div className="boot-card boot-loading">
          <div className="brand-mark">P</div>
          <p>正在连接 Partner…</p>
        </div>
      </div>
    );
  }

  if (!auth.csrf) {
    return (
      <LoginScreen
        onLogin={(next) => setAuth(next)}
      />
    );
  }

  return (
    <ErrorBoundary>
      <Shell csrf={auth.csrf} backend={auth.backend} />
    </ErrorBoundary>
  );
}
