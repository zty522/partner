// Auth gate, shown only when GET /api/session reports no CSRF token.
import { useState } from "react";
import type { FormEvent } from "react";
import { api } from "../lib/api";
import type { BackendInfo, Subject } from "../lib/api";

export interface AuthState {
  csrf?: string;
  subject?: Subject;
  backend?: BackendInfo;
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
      let backend: BackendInfo | undefined;
      try {
        backend = (await api.session()).backend;
      } catch {
        backend = undefined;
      }
      onLogin({ csrf: result.csrf_token, subject: result.subject, backend });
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
            <div className="auth-name">Partner</div>
            <div className="auth-sub">本地优先 · 通用 Agent Harness</div>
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
          <button type="submit" className="btn-primary" disabled={busy || !token.trim()}>
            {busy ? "正在进入…" : "进入工作台"}
          </button>
        </div>
        {error ? <p className="err">{error}</p> : null}
      </form>
    </div>
  );
}
