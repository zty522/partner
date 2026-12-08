import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { api, Subject } from "../lib/api";
import { pageLabel, pathForPage } from "../lib/views";
import type { Page } from "../lib/views";

export interface AuthState {
  csrf?: string;
  subject?: Subject;
}

function Brand({ onNavigate }: { onNavigate?: (page: Page) => void }) {
  return (
    <a
      className="topbar-brand"
      href="/"
      onClick={(event) => {
        event.preventDefault();
        onNavigate?.("chat");
      }}
    >
      <span className="brand-mark">P</span>
      <span>
        <span className="topbar-name">Partner</span>
        <span className="topbar-sub">研究工作台</span>
      </span>
    </a>
  );
}

export function PageNav({
  page,
  onNavigate,
}: {
  page: Page;
  onNavigate: (page: Page) => void;
}) {
  return (
    <nav className="topnav" aria-label="页面导航">
      {(["chat", "work"] as Page[]).map((item) => (
        <a
          key={item}
          className={page === item ? "active" : ""}
          href={pathForPage(item)}
          aria-current={page === item ? "page" : undefined}
          onClick={(event) => {
            event.preventDefault();
            onNavigate(item);
          }}
        >
          {pageLabel(item)}
        </a>
      ))}
    </nav>
  );
}

export function TopBar({
  auth,
  page,
  onNavigate,
  children,
}: {
  auth: AuthState;
  page?: Page;
  onNavigate?: (page: Page) => void;
  children?: ReactNode;
}) {
  return (
    <header className="topbar">
      <Brand onNavigate={onNavigate} />
      {page && onNavigate ? <PageNav page={page} onNavigate={onNavigate} /> : null}
      <div className="topbar-right">
        {children}
        {auth.subject && (
          <span className="subject" title={auth.subject.subject_id}>
            {auth.subject.display_name}
          </span>
        )}
      </div>
    </header>
  );
}

export function LoginScreen({ onLogin }: { onLogin: (auth: AuthState) => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = token.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api.login(trimmed);
      onLogin({ csrf: result.csrf_token, subject: result.subject });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <div className="auth-screen">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <span className="brand-mark">P</span>
          <div>
            <div className="topbar-name">Partner</div>
            <div className="topbar-sub">研究工作台</div>
          </div>
        </div>
        <h1>进入工作台</h1>
        <p>请粘贴启动服务时终端里打印的访问令牌。会话状态保存在浏览器里，下次打开无需重复输入。</p>
        <div className="login-form">
          <input
            type="password"
            value={token}
            placeholder="访问令牌"
            autoFocus
            onChange={(event) => setToken(event.target.value)}
          />
          <button type="submit" className="primary" disabled={busy || !token.trim()}>
            {busy ? "正在进入…" : "进入工作台"}
          </button>
        </div>
        {error && <p className="err">{error}</p>}
      </form>
    </div>
  );
}
