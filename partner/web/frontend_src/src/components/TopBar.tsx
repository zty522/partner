import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { api, Subject } from "../lib/api";

export interface AuthState {
  csrf?: string;
  subject?: Subject;
}

function Brand({ withSub = true }: { withSub?: boolean }) {
  return (
    <a className="topbar-brand" href="/" onClick={(event) => event.preventDefault()}>
      <span className="brand-mark">P</span>
      <span>
        <span className="topbar-name">Partner</span>
        {withSub && <span className="topbar-sub">研究工作台</span>}
      </span>
    </a>
  );
}

export function TopBar({ auth, children }: { auth: AuthState; children?: ReactNode }) {
  return (
    <header className="topbar">
      <Brand />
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
