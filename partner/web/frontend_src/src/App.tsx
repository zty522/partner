import { useCallback, useEffect, useState } from "react";
import { Chat } from "./pages/Chat";
import { Work } from "./pages/Work";
import { AuthState, LoginScreen } from "./components/TopBar";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { api } from "./lib/api";
import { pageFromPath, pathForPage } from "./lib/views";
import type { Page } from "./lib/views";

const BASE_TITLE = "Partner 研究工作台";

export function App() {
  // Two real pages: "/" is the chat surface, "/work" is the workbench.  The
  // server serves the same index.html for both, so navigation only needs
  // history.pushState + a popstate listener.
  const [page, setPage] = useState<Page>(() => pageFromPath(window.location.pathname));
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

  useEffect(() => {
    const onPopState = () => setPage(pageFromPath(window.location.pathname));
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    document.title = page === "work" ? `工作台 · ${BASE_TITLE}` : BASE_TITLE;
  }, [page]);

  const navigate = useCallback((next: Page) => {
    const path = pathForPage(next);
    if (window.location.pathname !== path) {
      window.history.pushState({ page: next }, "", path);
    }
    setPage(next);
    window.scrollTo({ top: 0 });
  }, []);

  if (!auth) {
    return (
      <div className="auth-screen">
        <p className="muted">正在连接 Partner…</p>
      </div>
    );
  }

  if (!auth.csrf) return <LoginScreen onLogin={setAuth} />;

  return (
    <ErrorBoundary>
      {page === "work" ? (
        <Work auth={auth} page={page} onNavigate={navigate} />
      ) : (
        <Chat csrf={auth.csrf} page={page} onNavigate={navigate} />
      )}
    </ErrorBoundary>
  );
}
