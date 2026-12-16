import { useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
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

// One fixed DSH-style topbar shared by the whole shell (对话 / 改进 / 系统):
// brand + accent/font controls (+ window controls inside PartnerApp).  Page
// navigation, 新对话 and conversation records live in the fixed left sidebar.
export function AppTopBar({
  onOpenSidebar,
  onHome,
}: {
  onOpenSidebar: () => void;
  onHome: () => void;
}) {
  const [isApp] = useState<boolean>(() => isPartnerApp());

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
        aria-label="打开导航"
        onClick={onOpenSidebar}
      >
        ☰
      </button>
      <a
        className="topbar-brand"
        href="/"
        aria-label="Partner"
        onClick={(event) => {
          event.preventDefault();
          onHome();
        }}
      >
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
      </a>
      <span className="topbar-spacer" />
      <div className="topbar-right">
        <ThemeControl />
        <FontSizeControl />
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
