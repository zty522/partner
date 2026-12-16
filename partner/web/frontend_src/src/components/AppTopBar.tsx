import { useEffect, useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { api } from "../lib/api";
import { FontSizeControl } from "./FontSizeControl";
import { ThemeControl } from "./ThemeControl";

declare global {
  interface Window {
    __PARTNER_APP__?: boolean;
    chrome?: { webview?: { postMessage: (message: string) => void } };
  }
}

function isPartnerApp(): boolean {
  if (typeof window === "undefined") return false;
  if (window.__PARTNER_APP__ !== true) return false;
  const webview = window.chrome && window.chrome.webview;
  return typeof webview?.postMessage === "function";
}

function postPartnerWindow(action: "minimize" | "maximize" | "close" | "drag"): void {
  try {
    window.chrome?.webview?.postMessage(JSON.stringify({ type: "partner-window", action }));
  } catch {
    /* host unavailable; ignore */
  }
}

function isBlankTitlebarTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el || typeof el.closest !== "function") return false;
  return !el.closest("a, button, input, select, textarea, .win-controls");
}

// One DSH-style titlebar shared by 对话 / 改进 / 系统: brand + page sub,
// protocol chip, page nav and new-chat.  Model selection lives in the composer
// only — never in two places at once.  Inside the native PartnerApp shell
// (window.__PARTNER_APP__ === true) the titlebar also owns window controls and
// dragging; plain browser tabs show nothing extra.
export function AppTopBar({
  onNewChat,
  onOpenSidebar,
}: {
  onNewChat: () => void;
  onOpenSidebar: () => void;
}) {
  const [protocolVersion, setProtocolVersion] = useState<number | null>(null);
  const [isApp] = useState<boolean>(() => isPartnerApp());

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

  function onTitlebarMouseDown(event: ReactMouseEvent<HTMLElement>) {
    if (!isApp || event.button !== 0 || !isBlankTitlebarTarget(event.target)) return;
    postPartnerWindow("drag");
  }

  function onTitlebarDoubleClick(event: ReactMouseEvent<HTMLElement>) {
    if (!isApp || !isBlankTitlebarTarget(event.target)) return;
    event.preventDefault();
    postPartnerWindow("maximize");
  }

  return (
    <header
      className={"app-topbar" + (isApp ? " partner-app" : "")}
      onMouseDown={onTitlebarMouseDown}
      onDoubleClick={onTitlebarDoubleClick}
    >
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
        {isApp ? (
          <div className="win-controls" data-testid="win-controls" role="group" aria-label="窗口控制">
            <button
              type="button"
              className="win-btn"
              data-win="minimize"
              aria-label="最小化"
              title="最小化"
              onClick={() => postPartnerWindow("minimize")}
            >
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <path d="M1 6h10" />
              </svg>
            </button>
            <button
              type="button"
              className="win-btn"
              data-win="maximize"
              aria-label="最大化"
              title="最大化/还原"
              onClick={() => postPartnerWindow("maximize")}
            >
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <rect x="1.5" y="1.5" width="9" height="9" />
              </svg>
            </button>
            <button
              type="button"
              className="win-btn win-close"
              data-win="close"
              aria-label="关闭"
              title="关闭"
              onClick={() => postPartnerWindow("close")}
            >
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <path d="M1.5 1.5l9 9M10.5 1.5l-9 9" />
              </svg>
            </button>
          </div>
        ) : null}
      </div>
    </header>
  );
}
