import { useEffect, useMemo, useRef, useState } from "react";
import type { BackendInfo, ConversationSummary } from "../lib/api";
import { fmtStamp } from "../lib/labels";
import { Chat } from "../pages/Chat";
import { displayConversationTitle } from "../lib/turn";
import { AppTopBar } from "./AppTopBar";
import { SettingsView } from "./SettingsView";
import { EMPTY_CHAT_SNAPSHOT, ShellBridgeContext } from "../lib/chatBridge";
import type { ChatListActions, ChatListSnapshot, ShellBridge } from "../lib/chatBridge";

function sameSnapshot(a: ChatListSnapshot, b: ChatListSnapshot): boolean {
  return (
    a.total === b.total &&
    a.hasMore === b.hasMore &&
    a.loadingMore === b.loadingMore &&
    (a.loading ?? false) === (b.loading ?? false) &&
    a.error === b.error &&
    a.activeId === b.activeId &&
    a.conversations.length === b.conversations.length &&
    a.conversations.every((row, index) => {
      const next = b.conversations[index];
      return (
        row.conversation_id === next.conversation_id &&
        row.title === next.title &&
        row.status === next.status &&
        row.last_activity_at === next.last_activity_at &&
        row.updated_at === next.updated_at
      );
    })
  );
}

type ShellView = "chat" | "settings" | "live";

// Chat-first shell: topbar + fixed sidebar + main area. The sidebar holds
// 新对话 / 对话记录 / 设置 — no other navigation entries (the former
// 待办/改进/系统/底座/子 Agent views are gone; legacy deep links fall back to
// 对话). 设置 switches the right-hand main area: the chat pane stays mounted
// (display:none) so switching back never loses the conversation state.
export function Shell({ csrf, backend }: { csrf: string; backend?: BackendInfo }) {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [snapshot, setSnapshot] = useState<ChatListSnapshot>(EMPTY_CHAT_SNAPSHOT);
  const [view, setView] = useState<ShellView>("chat");

  const actionsRef = useRef<ChatListActions | null>(null);
  const convScrollRef = useRef<HTMLDivElement | null>(null);

  const bridge = useMemo<ShellBridge>(
    () => ({
      register: (next, actions) => {
        actionsRef.current = actions;
        setSnapshot((prev) => (sameSnapshot(prev, next) ? prev : next));
      },
    }),
    [],
  );

  // Chat-only entry: normalize legacy deep links (/improve, /todo, /system, ...)
  // back to the conversation view and keep the window title in sync with the view.
  useEffect(() => {
    if (window.location.pathname !== "/") {
      window.history.replaceState({}, "", "/");
    }
  }, []);

  useEffect(() => {
    document.title = view === "settings"
      ? "Partner · 设置"
      : view === "live"
        ? "Partner · 实时控制台"
        : "Partner · 对话";
  }, [view]);

  // Back from 设置 lands on the conversation view (new chat or an existing one).
  const handleNewChat = () => {
    setView("chat");
    actionsRef.current?.newChat();
    setSidebarOpen(false);
  };

  const handleOpenConversation = (conversationId: string) => {
    setView("chat");
    actionsRef.current?.open(conversationId);
    setSidebarOpen(false);
  };

  const handleOpenSettings = () => {
    setView("settings");
    setSidebarOpen(false);
  };

  const handleOpenLive = () => {
    setView("live");
    setSidebarOpen(false);
  };

  const handleConversationScroll = () => {
    const node = convScrollRef.current;
    if (!node || snapshot.loadingMore || !snapshot.hasMore) return;
    if (node.scrollHeight - node.scrollTop - node.clientHeight < 80) {
      actionsRef.current?.loadMore();
    }
  };

  return (
    <div className="app-shell shell-root" data-backend={backend?.label || undefined}>
      <AppTopBar onOpenSidebar={() => setSidebarOpen(true)} onHome={() => setSidebarOpen(false)} />
      <div className="shell-body">
        <aside className={"sidebar shell-sidebar" + (sidebarOpen ? " open" : "")} aria-label="主导航">
          <button
            type="button"
            className="shell-new-chat"
            data-testid="new-chat"
            onClick={handleNewChat}
          >
            <span aria-hidden="true">＋</span> 新对话
          </button>

          <div className="sidebar-head shell-conv-head">
            <span className="sidebar-title">对话记录</span>
            <span className="sidebar-count">{snapshot.total || snapshot.conversations.length}</span>
          </div>
          <div
            className="conv-scroll shell-conv-scroll"
            ref={convScrollRef}
            onScroll={handleConversationScroll}
            data-testid="conversation-list"
          >
            {snapshot.error ? (
              <div className="conv-error">
                <p>对话列表读取失败：{snapshot.error}</p>
                <button type="button" className="ghost" onClick={() => actionsRef.current?.retry()}>
                  重试
                </button>
              </div>
            ) : snapshot.conversations.length === 0 ? (
              <div className="conv-empty">
                {snapshot.loading ? "加载中…" : "还没有对话。发一条消息就会自动出现。"}
              </div>
            ) : (
              <>
                {snapshot.conversations.map((item: ConversationSummary) => (
                  <div
                    className={
                      "conv-item-row" +
                      (item.conversation_id === snapshot.activeId ? " active" : "")
                    }
                    key={item.conversation_id}
                  >
                    <button
                      type="button"
                      className="conv-item"
                      onClick={() => handleOpenConversation(item.conversation_id)}
                    >
                      <span className="conv-row-copy">
                        <span className="conv-row-title" title={item.title || "新对话"}>{displayConversationTitle(item.title)}</span>
                        <span className="conv-row-meta">
                          <time
                            className="conv-row-time"
                            dateTime={String(item.last_activity_at || item.updated_at || "")}
                          >
                            {fmtStamp(item.last_activity_at || item.updated_at)}
                          </time>
                          {item.status === "running" && (
                            <span className="conv-running-label">运行中</span>
                          )}
                        </span>
                      </span>
                    </button>
                    <button
                      type="button"
                      className="conv-rename"
                      aria-label="重命名对话"
                      title="重命名对话"
                      onClick={(event) => {
                        event.stopPropagation();
                        actionsRef.current?.rename(item);
                      }}
                    >
                      ✎
                    </button>
                  </div>
                ))}
                {snapshot.hasMore ? (
                  <button
                    type="button"
                    className="ghost conv-load-more"
                    disabled={snapshot.loadingMore}
                    onClick={() => actionsRef.current?.loadMore()}
                  >
                    {snapshot.loadingMore
                      ? "加载中…"
                      : `加载更多（剩余 ${Math.max(0, snapshot.total - snapshot.conversations.length)}）`}
                  </button>
                ) : null}
              </>
            )}
          </div>

          <button
            type="button"
            className={"sidebar-foot shell-settings-btn shell-live-btn" + (view === "live" ? " active" : "")}
            data-testid="shell-live"
            aria-pressed={view === "live"}
            onClick={handleOpenLive}
          >
            <span className="settings-glyph" aria-hidden="true">◉</span>
            <span>实时控制台</span>
            <span className="settings-hint" aria-hidden="true">屏幕 · 动作 · 取消</span>
          </button>

          <button
            type="button"
            className={"sidebar-foot shell-settings-btn" + (view === "settings" ? " active" : "")}
            data-testid="shell-settings"
            aria-pressed={view === "settings"}
            onClick={handleOpenSettings}
          >
            <span className="settings-glyph" aria-hidden="true">⚙</span>
            <span>设置</span>
            <span className="settings-hint" aria-hidden="true">远程 · API · 位置</span>
          </button>
        </aside>

        {sidebarOpen ? (
          <button
            type="button"
            className="drawer-backdrop show"
            aria-label="关闭导航"
            onClick={() => setSidebarOpen(false)}
          />
        ) : null}

        <div className="shell-main" data-view={view} data-testid="shell-main">
          <div
            className="view-pane chat-pane"
            data-testid="view-chat"
            style={{ display: view === "chat" ? "flex" : "none" }}
            aria-hidden={view !== "chat"}
          >
            <ShellBridgeContext.Provider value={bridge}>
              <Chat csrf={csrf} />
            </ShellBridgeContext.Provider>
          </div>
          {view === "settings" ? (
            <div className="view-pane settings-pane" data-testid="view-settings" style={{ display: "flex" }}>
              <SettingsView csrf={csrf} />
            </div>
          ) : null}
          {view === "live" ? (
            <div className="view-pane live-pane" data-testid="view-live" style={{ display: "flex" }}>
              <iframe
                className="live-frame"
                data-testid="live-console-frame"
                src="/cua-live"
                title="实时控制台"
              />
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
