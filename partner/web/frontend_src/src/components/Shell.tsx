import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { BackendInfo, ConversationSummary } from "../lib/api";
import { api } from "../lib/api";
import { fmtStamp } from "../lib/labels";
import { Chat } from "../pages/Chat";
import { Subagents } from "./Subagents";
import { Bases } from "./Bases";
import { displayConversationTitle } from "../lib/turn";
import { AppTopBar } from "./AppTopBar";
import { EMPTY_CHAT_SNAPSHOT, ShellBridgeContext } from "../lib/chatBridge";
import type { ChatListActions, ChatListSnapshot, ShellBridge } from "../lib/chatBridge";

type ShellView = "chat" | "agents" | "bases" | "todo" | "improve" | "system";
type ImproveTab = "items" | "checks" | "evolution";
type EmbedView = "todo" | ImproveTab;

const IMPROVE_TABS: { id: ImproveTab; label: string; icon: string }[] = [
  { id: "items", label: "改进项", icon: "▤" },
  { id: "checks", label: "检查项", icon: "◈" },
  { id: "evolution", label: "实验", icon: "◎" },
];
const TAB_IDS = IMPROVE_TABS.map((row) => row.id);

type ImproveCounts = Partial<Record<EmbedView, number>>;

function parseLocation(): { view: ShellView; improveTab: ImproveTab } {
  if (typeof window === "undefined") return { view: "chat", improveTab: "items" };
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/system") return { view: "system", improveTab: "items" };
  if (path === "/agents") return { view: "agents", improveTab: "items" };
  if (path === "/bases") return { view: "bases", improveTab: "items" };
  if (path === "/todo") return { view: "todo", improveTab: "items" };
  if (path === "/improve" || path.startsWith("/improve/")) {
    const seg = path.split("/")[2] || "";
    let q = "";
    try {
      q = new URLSearchParams(window.location.search).get("view") || "";
    } catch {
      q = "";
    }
    const raw = seg || q;
    // Legacy deep links: experiments/history now live inside 实验 (experimental tab).
    if (raw === "todo") return { view: "todo", improveTab: "items" };
    if (raw === "experiments" || raw === "history") return { view: "improve", improveTab: "evolution" };
    if (TAB_IDS.includes(raw as ImproveTab)) return { view: "improve", improveTab: raw as ImproveTab };
    return { view: "improve", improveTab: "items" };
  }
  return { view: "chat", improveTab: "items" };
}

function pathFor(view: ShellView, improveTab: ImproveTab): string {
  if (view === "system") return "/system";
  if (view === "agents") return "/agents";
  if (view === "bases") return "/bases";
  if (view === "todo") return "/todo";
  if (view === "improve") return improveTab === "items" ? "/improve" : `/improve/${improveTab}`;
  return "/";
}

function sameSnapshot(a: ChatListSnapshot, b: ChatListSnapshot): boolean {
  return (
    a.total === b.total &&
    a.hasMore === b.hasMore &&
    a.loadingMore === b.loadingMore &&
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

// Fixed DSH-style shell: topbar + fixed sidebar + switchable main area.
// Sidebar (2026-12-16 v3): 新对话 / 待办 / 改进 (3 tabs) / 对话记录 / 系统.
// The improve embed iframe is shared by 待办 and 改进 (postMessage view, no reload).
export function Shell({ csrf, backend }: { csrf: string; backend?: BackendInfo }) {
  const initial = useMemo(parseLocation, []);
  const [view, setView] = useState<ShellView>(initial.view);
  const [improveTab, setImproveTab] = useState<ImproveTab>(initial.improveTab);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [systemLoaded, setSystemLoaded] = useState<boolean>(initial.view === "system");
  const [snapshot, setSnapshot] = useState<ChatListSnapshot>(EMPTY_CHAT_SNAPSHOT);
  const [improveCounts, setImproveCounts] = useState<ImproveCounts>({});
  const [healthOk, setHealthOk] = useState<boolean | null>(null);

  const actionsRef = useRef<ChatListActions | null>(null);
  const improveRef = useRef<HTMLIFrameElement | null>(null);
  const systemRef = useRef<HTMLIFrameElement | null>(null);
  const convScrollRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<ShellView>(view);
  const tabRef = useRef<ImproveTab>(improveTab);
  viewRef.current = view;
  tabRef.current = improveTab;
  const initialEmbedView: EmbedView = initial.view === "todo" ? "todo" : initial.improveTab;
  const [improveSrc] = useState<string>(`/embed/improve?embed=1&view=${initialEmbedView}`);

  const bridge = useMemo<ShellBridge>(
    () => ({
      register: (next, actions) => {
        actionsRef.current = actions;
        setSnapshot((prev) => (sameSnapshot(prev, next) ? prev : next));
      },
    }),
    [],
  );

  const navigate = useCallback(
    (nextView: ShellView, nextTab: ImproveTab = tabRef.current) => {
      const path = pathFor(nextView, nextTab);
      const current = window.location.pathname + window.location.search;
      if (current !== path) {
        window.history.pushState({ view: nextView, improveTab: nextTab }, "", path);
      }
      setView(nextView);
      setImproveTab(nextTab);
      setSidebarOpen(false);
      if (nextView === "system") setSystemLoaded(true);
    },
    [],
  );

  useEffect(() => {
    const onPop = () => {
      const next = parseLocation();
      setView(next.view);
      setImproveTab(next.improveTab);
      setSidebarOpen(false);
      if (next.view === "system") setSystemLoaded(true);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  // Window title follows the active view (PartnerApp mirrors document.title).
  useEffect(() => {
    document.title =
      view === "todo"
        ? "Partner · 待办"
        : view === "improve"
          ? "Partner · 改进"
          : view === "system"
            ? "Partner · 系统"
            : "Partner · 对话";
  }, [view]);

  // Tell the shared improve iframe which view it should render.
  useEffect(() => {
    const win = improveRef.current?.contentWindow;
    if (!win) return;
    const embedView: EmbedView = view === "todo" ? "todo" : improveTab;
    try {
      win.postMessage({ type: "partner-shell", action: "view", view: embedView }, "*");
    } catch {
      /* iframe not ready */
    }
  }, [view, improveTab, systemLoaded]);

  // Improve iframe reports sidebar counts.
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const data = event.data as
        | { type?: string; event?: string; counts?: ImproveCounts; view?: string }
        | null;
      if (!data || data.type !== "partner-improve" || data.event !== "state") return;
      if (event.source !== improveRef.current?.contentWindow) return;
      // The embed can change its own view (e.g. a "去检查项" link in 待办);
      // mirror that into the shell tab/URL so sidebar and content stay in sync.
      const reported = String(data.view || "");
      const expected: EmbedView = view === "todo" ? "todo" : improveTab;
      if (reported && reported !== expected) {
        if (reported === "todo") navigate("todo");
        else if (TAB_IDS.includes(reported as ImproveTab)) navigate("improve", reported as ImproveTab);
      }
      const counts = data.counts || {};
      setImproveCounts((prev) => {
        const next: ImproveCounts = { ...prev };
        let changed = false;
        for (const id of ["todo", ...TAB_IDS] as EmbedView[]) {
          const value = Number(counts[id]);
          if (Number.isFinite(value) && prev[id] !== value) {
            next[id] = value;
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [view, improveTab, navigate]);

  // Health/status line for the sidebar footer.
  useEffect(() => {
    let cancelled = false;
    const ping = () => {
      api
        .healthz()
        .then((value) => {
          if (!cancelled) setHealthOk(!!value.ok);
        })
        .catch(() => {
          if (!cancelled) setHealthOk(false);
        });
    };
    void ping();
    const timer = window.setInterval(ping, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  // Sync accent theme + font size into embed iframes (they are separate docs).
  const syncIframeChrome = useCallback(() => {
    let font = 16;
    try {
      const stored = Number(window.localStorage.getItem("partner.font-size"));
      if (Number.isFinite(stored) && stored >= 10 && stored <= 22) font = stored;
    } catch {
      /* storage unavailable */
    }
    const zoom = Math.max(0.8, Math.min(1.5, font / 16));
    const rootStyle = window.getComputedStyle(document.documentElement);
    const accent = rootStyle.getPropertyValue("--accent").trim();
    const strong = rootStyle.getPropertyValue("--accent-strong").trim();
    const soft = rootStyle.getPropertyValue("--accent-soft").trim();
    const border = rootStyle.getPropertyValue("--accent-border").trim();
    for (const ref of [improveRef, systemRef]) {
      const doc = ref.current?.contentDocument;
      if (!doc || !doc.documentElement) continue;
      const el = doc.documentElement;
      if (accent) el.style.setProperty("--accent", accent);
      if (strong) el.style.setProperty("--accent-strong", strong);
      if (soft) el.style.setProperty("--accent-soft", soft);
      if (border) {
        el.style.setProperty("--accent-border", border);
        el.style.setProperty("--accent-line", border);
      }
      if (doc.body) {
        (doc.body.style as CSSStyleDeclaration & { zoom?: string }).zoom =
          zoom === 1 ? "" : String(zoom);
      }
    }
  }, []);

  useEffect(() => {
    syncIframeChrome();
    const observer = new MutationObserver(() => {
      syncIframeChrome();
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-accent", "style"],
    });
    return () => observer.disconnect();
  }, [syncIframeChrome]);

  const onIframeLoad = () => {
    syncIframeChrome();
    const win = improveRef.current?.contentWindow;
    if (win) {
      const embedView: EmbedView = viewRef.current === "todo" ? "todo" : tabRef.current;
      try {
        win.postMessage({ type: "partner-shell", action: "view", view: embedView }, "*");
      } catch {
        /* ignore */
      }
    }
  };

  const handleNewChat = () => {
    actionsRef.current?.newChat();
    navigate("chat");
  };

  const handleOpenConversation = (conversationId: string) => {
    actionsRef.current?.open(conversationId);
    navigate("chat");
  };

  const handleConversationScroll = () => {
    const node = convScrollRef.current;
    if (!node || snapshot.loadingMore || !snapshot.hasMore) return;
    if (node.scrollHeight - node.scrollTop - node.clientHeight < 80) {
      actionsRef.current?.loadMore();
    }
  };

  const countText = (id: EmbedView): string => {
    const value = improveCounts[id];
    return value == null ? "—" : String(value);
  };

  const embedVisible = view === "todo" || view === "improve";

  return (
    <div className="app-shell shell-root">
      <AppTopBar onOpenSidebar={() => setSidebarOpen(true)} onHome={() => navigate("chat")} />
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

          <nav className="shell-nav" aria-label="主导航项">
            <button
              type="button"
              className={"shell-nav-item" + (view === "todo" ? " active" : "")}
              data-testid="nav-todo"
              aria-current={view === "todo" ? "page" : undefined}
              onClick={() => navigate("todo")}
            >
              <span className="ico" aria-hidden="true">◐</span>
              <span className="lbl">待办</span>
              <span className="cnt">{countText("todo")}</span>
            </button>
            <button
              type="button"
              className={"shell-nav-item" + (view === "agents" ? " active" : "")}
              data-testid="nav-agents"
              aria-current={view === "agents" ? "page" : undefined}
              onClick={() => navigate("agents")}
            >
              <span className="ico" aria-hidden="true">⧉</span>
              <span className="lbl">子 Agent</span>
            </button>
            <button
              type="button"
              className={"shell-nav-item" + (view === "bases" ? " active" : "")}
              data-testid="nav-bases"
              aria-current={view === "bases" ? "page" : undefined}
              onClick={() => navigate("bases")}
            >
              <span className="ico" aria-hidden="true">▦</span>
              <span className="lbl">底座</span>
            </button>
            <button
              type="button"
              className={"shell-nav-item" + (view === "improve" ? " active" : "")}
              data-testid="nav-improve"
              aria-current={view === "improve" ? "page" : undefined}
              onClick={() => navigate("improve", improveTab)}
            >
              <span className="ico" aria-hidden="true">▤</span>
              <span className="lbl">改进</span>
            </button>
          </nav>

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
              <div className="conv-empty">还没有对话。发一条消息就会自动出现。</div>
            ) : (
              <>
                {snapshot.conversations.map((item: ConversationSummary) => (
                  <div
                    className={
                      "conv-item-row" +
                      (view === "chat" && item.conversation_id === snapshot.activeId ? " active" : "")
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

          <nav className="shell-bottom-nav" aria-label="系统">
            <button
              type="button"
              className={"shell-nav-item" + (view === "system" ? " active" : "")}
              data-testid="nav-system"
              aria-current={view === "system" ? "page" : undefined}
              onClick={() => navigate("system")}
            >
              <span className="ico" aria-hidden="true">⚙</span>
              <span className="lbl">系统</span>
            </button>
          </nav>
          <div
            className="sidebar-foot"
            data-testid="shell-status"
            title={
              backend
                ? `后端：${backend.label} · ${backend.hostname} · ${backend.os} · ${backend.address}`
                : "后端位置由 /api/session 实时返回"
            }
          >
            <span className={"status-dot" + (healthOk === false ? " off" : "")} />
            <span>{healthOk === null ? "连接中…" : healthOk ? "后端在线" : "后端离线"}</span>
            {backend ? <span className="sidebar-backend">{backend.label}</span> : null}
          </div>
        </aside>

        {sidebarOpen ? (
          <button
            type="button"
            className="drawer-backdrop show"
            aria-label="关闭导航"
            onClick={() => setSidebarOpen(false)}
          />
        ) : null}

        <div className="shell-main" data-view={view}>
          <div
            className="view-pane bases-pane"
            data-testid="view-bases"
            aria-hidden={view !== "bases"}
            style={{ display: view === "bases" ? "flex" : "none" }}
          >
            <Bases csrf={csrf} />
          </div>
          <div
            className="view-pane agents-pane"
            data-testid="view-agents"
            aria-hidden={view !== "agents"}
            style={{ display: view === "agents" ? "flex" : "none" }}
          >
            <Subagents csrf={csrf} />
          </div>
          <div
            className="view-pane chat-pane"
            data-testid="view-chat"
            aria-hidden={view !== "chat"}
            style={{ display: view === "chat" ? "flex" : "none" }}
          >
            <ShellBridgeContext.Provider value={bridge}>
              <Chat csrf={csrf} />
            </ShellBridgeContext.Provider>
          </div>
          <div
            className="view-pane iframe-pane"
            data-testid="view-improve"
            data-mode={view === "todo" ? "todo" : "improve"}
            aria-hidden={!embedVisible}
            style={{ display: embedVisible ? "flex" : "none" }}
          >
            {view === "improve" ? (
              <div className="improve-tabs" role="tablist" aria-label="改进视图" data-testid="improve-tabs">
                {IMPROVE_TABS.map((tab) => {
                  const active = improveTab === tab.id;
                  return (
                    <button
                      type="button"
                      key={tab.id}
                      role="tab"
                      className={"improve-tab" + (active ? " active" : "")}
                      data-testid={`improve-tab-${tab.id}`}
                      aria-selected={active}
                      aria-controls="improve-embed"
                      onClick={() => navigate("improve", tab.id)}
                    >
                      <span className="ico" aria-hidden="true">{tab.icon}</span>
                      <span>{tab.label}</span>
                      <span className="cnt">{countText(tab.id)}</span>
                    </button>
                  );
                })}
              </div>
            ) : null}
            <iframe
              ref={improveRef}
              id="improve-embed"
              className="embed-frame"
              title={view === "todo" ? "待办" : "改进"}
              src={improveSrc}
              onLoad={onIframeLoad}
            />
          </div>
          {systemLoaded ? (
            <div
              className="view-pane iframe-pane"
              data-testid="view-system"
              aria-hidden={view !== "system"}
              style={{ display: view === "system" ? "flex" : "none" }}
            >
              <iframe
                ref={systemRef}
                className="embed-frame"
                title="系统"
                src="/embed/system?embed=1"
                onLoad={syncIframeChrome}
              />
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
