import React, { useState } from "react";
import { api, Subject } from "../lib/api";

export function TopBar({
  auth,
  onLogin,
  children,
}: {
  auth: { csrf?: string; subject?: Subject } | null;
  onLogin: (a: any) => void;
  children?: React.ReactNode;
}) {
  const [token, setToken] = useState("");
  const [err, setErr] = useState<string | null>(null);

  async function submitLogin(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    try {
      const r = await api.login(token.trim());
      onLogin({ csrf: r.csrf_token, subject: r.subject });
    } catch (e: any) {
      setErr(e.message);
    }
  }

  const brand = (
    <a className="topbar-brand" href="/" onClick={(event) => event.preventDefault()}>
      <div className="brand-mark">P</div>
      <span className="topbar-name">Partner Observatory</span>
    </a>
  );

  if (auth?.subject) {
    return (
      <header className="topbar">
        {brand}
        <div className="topbar-right">
          {children}
          <span className="subject">
            已登录：{auth.subject.display_name}（{auth.subject.subject_id}）
          </span>
        </div>
      </header>
    );
  }
  return (
    <header className="topbar">
      {brand}
      <form onSubmit={submitLogin} className="login-form">
        <input
          placeholder="粘贴启动时显示的访问令牌"
          type="password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
        <button type="submit">进入工作台</button>
        {err && <span className="err">{err}</span>}
      </form>
    </header>
  );
}
