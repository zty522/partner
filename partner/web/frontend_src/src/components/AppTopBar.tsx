import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { FontSizeControl } from "./FontSizeControl";
import { ThemeControl } from "./ThemeControl";

// One DSH-style titlebar shared by 对话 / 改进 / 系统: brand + page sub,
// protocol chip, page nav and new-chat.  Model selection lives in the composer
// only — never in two places at once.
export function AppTopBar({
  onNewChat,
  onOpenSidebar,
}: {
  onNewChat: () => void;
  onOpenSidebar: () => void;
}) {
  const [protocolVersion, setProtocolVersion] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .improveSystem()
      .then((data) => {
        if (cancelled) return;
        const version = Number(data?.protocol_version);
        setProtocolVersion(Number.isFinite(version) ? version : null);
      })
      .catch(() => {
        /* chip falls back to 协议 v—; navigation must never depend on it */
      });
    return () => {
      cancelled = true;
    };
  }, []);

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
      <a className="topbar-brand" href="/" aria-label="Partner 对话">
        <img
          className="topbar-brand-img"
          src="/static/brand/favicon-crimson.png"
          alt=""
          aria-hidden="true"
          onError={(event) => {
            (event.currentTarget as HTMLImageElement).style.display = "none";
          }}
        />
        <span className="topbar-brand-name">Partner</span>
        <span className="topbar-brand-sub">对话</span>
      </a>
      <span className="topbar-protocol" title="交互协议版本">
        <span className="topbar-protocol-dot" aria-hidden="true" />
        <span>协议 v{protocolVersion == null ? "—" : protocolVersion}</span>
      </span>
      <span className="topbar-spacer" />
      <div className="topbar-right">
        <ThemeControl />
        <FontSizeControl />
        <nav className="topbar-nav" aria-label="页面导航">
          <a className="topbar-link active" href="/" aria-current="page">
            对话
          </a>
          <a className="topbar-link" href="/improve">
            改进
          </a>
          <a className="topbar-link" href="/system">
            系统
          </a>
        </nav>
        <button type="button" className="btn-primary topbar-new" onClick={onNewChat}>
          ＋ 新对话
        </button>
      </div>
    </header>
  );
}
