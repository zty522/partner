// The single page of the console: conversation list + bubble thread + composer.
// One user message goes to POST /api/turn; the backend decides chat vs. work.
// While anything is pending the page polls GET /api/chat/<conv> once per second
// and replaces the message list by id — existing bubbles are never rewritten in
// place, and work bubbles keep their own expand state across polls.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { AppTopBar } from "../components/AppTopBar";
import { ModelSelect } from "../components/ModelSelect";
import type { ModelPickerState } from "../components/ModelSelect";
import { SystemPanel } from "../components/SystemPanel";
import { EvolutionPanel } from "../components/EvolutionPanel";
import { WorkBubble } from "../components/WorkBubble";
import { api } from "../lib/api";
import type { ApprovalRecord, BackendInfo, ConversationSummary, RawConversation } from "../lib/api";
import { fmtClock, fmtStamp } from "../lib/labels";
import { useModelCatalog } from "../lib/model";
import { RichText } from "../lib/rich";
import { bubbleCopyText, isPending, normalizeConversation, TERMINAL_WORK } from "../lib/turn";
import type { ChatItem } from "../lib/turn";

const EXAMPLES = [
  { title: "解释现状", text: "帮我解释一下这个项目现在做到哪一步了。" },
  { title: "总结结果", text: "看一下最近的运行结果，用三句话总结给我。" },
  { title: "跑一次工作", text: "帮我跑一次完整的回归实验，完成后给我一份报告。" },
];

const FEATURES = [
  {
    title: "单入口 · 自动路由",
    text: "一条消息自动判断：能直接回答的直接答，需要多步执行的转成可展开的工作。",
  },
  {
    title: "事件流 · 全链路留痕",
    text: "每次工具调用、失败与产物都进入事件轨迹，结果与证据可在系统面板回溯。",
  },
  {
    title: "证据门禁 · 受控自进化",
    text: "候选修改在隔离副本里跑真实测试，证据不足不会晋升，也不影响生产。",
  },
];

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function fmtRemaining(seconds: number): string {
  if (seconds <= 0) return "已超时";
  if (seconds < 60) return `${seconds} 秒后自动拒绝`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return `${minutes} 分 ${rest} 秒后自动拒绝`;
}

// One confirmation card per pending write/execute tool call.  The turn request
// is blocked on the server until 允许 / 拒绝 is clicked here (or it times out).
function ApprovalCard({
  record,
  remaining,
  busy,
  onDecide,
}: {
  record: ApprovalRecord;
  remaining: number;
  busy: boolean;
  onDecide: (approvalId: string, allow: boolean) => void;
}) {
  return (
    <div className={"approval-card" + (remaining <= 15 ? " urgent" : "")} role="alert">
      <div className="approval-head">
        <span className="approval-badge">待审批工具调用</span>
        <strong className="approval-tool">{record.tool}</strong>
        <span className="approval-time">{fmtRemaining(remaining)}</span>
      </div>
      <div className="approval-preview" title={record.preview || ""}>
        <code>{record.preview || "（没有参数）"}</code>
      </div>
      <div className="approval-foot">
        <span className="approval-note">
          该工具会写文件或执行命令，允许后这一轮才会继续。
        </span>
        <div className="approval-actions">
          <button
            type="button"
            className="btn-primary approval-allow"
            disabled={busy}
            onClick={() => onDecide(record.approval_id, true)}
          >
            {busy ? "处理中…" : "允许"}
          </button>
          <button
            type="button"
            className="approval-deny"
            disabled={busy}
            onClick={() => onDecide(record.approval_id, false)}
          >
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}

function CopyBubbleButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);
  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);
  const copy = async () => {
    const value = String(text || "").trim();
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      const area = document.createElement("textarea");
      area.value = value;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };
  return (
    <button
      type="button"
      className={"copy-bubble" + (copied ? " is-copied" : "")}
      onClick={() => void copy()}
      aria-label={copied ? "已复制" : "复制此条内容"}
      title={copied ? "已复制" : "复制此条内容"}
    >
      <span aria-hidden="true">{copied ? "✓" : "⧉"}</span>
      <span>{copied ? "已复制" : "复制"}</span>
    </button>
  );
}

function MessageRow({ item, onRetry }: { item: ChatItem; onRetry: () => void }) {
  if (item.role === "user") {
    return (
      <div className="msg-row user">
        <div className="msg-stack">
          <div className="bubble bubble-user">{item.text}</div>
          <div className="msg-meta">
            <span className="msg-time">{fmtClock(item.ts)}</span>
            <CopyBubbleButton text={bubbleCopyText(item)} />
          </div>
        </div>
      </div>
    );
  }
  const isWork = item.kind === "work" && !!item.work;
  return (
    <div className="msg-row assistant">
      <span className={"msg-avatar" + (isWork ? " work-avatar" : "")}>{isWork ? "工" : "P"}</span>
      <div className="msg-stack">
        {isWork ? (
          <WorkBubble item={item} onRetry={onRetry} />
        ) : item.status === "thinking" ? (
          <div className="bubble bubble-assistant">
            <span className="bubble-thinking">
              <span className="thinking-dots">
                <i />
                <i />
                <i />
              </span>
              正在思考…
            </span>
          </div>
        ) : (
          <div
            className={
              "bubble bubble-assistant" + (item.status === "error" ? " is-error" : "")
            }
          >
            <RichText text={item.text || "（没有内容）"} />
          </div>
        )}
        <div className="msg-meta">
          <span className="msg-time">{fmtClock(item.ts)}</span>
          <CopyBubbleButton text={bubbleCopyText(item)} />
          {item.status === "error" && !isWork ? (
            <>
              <span className="err">回答失败</span>
              <button type="button" className="retry-link" onClick={onRetry}>
                重试
              </button>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function EmptyState({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="chat-empty">
      <div className="empty-mark">
        <div className="empty-mark-art" role="img" aria-label="Partner" />
      </div>
      <h2>可追溯、可自进化的智能体工作台</h2>
      <p>
        单入口对话与工作自动路由，事件轨迹、结果、证据与产物全部留痕；
        它还能在隔离环境里验证自己的改进，由门禁决定是否晋升。
      </p>
      <div className="feature-grid">
        {FEATURES.map((feature) => (
          <div className="feature-card" key={feature.title}>
            <strong>{feature.title}</strong>
            <span>{feature.text}</span>
          </div>
        ))}
      </div>
      <div className="example-grid">
        {EXAMPLES.map((example) => (
          <button
            type="button"
            key={example.title}
            className="example-card"
            onClick={() => onPick(example.text)}
          >
            <strong>{example.title}</strong>
            <span>{example.text}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export function Chat({ csrf, backend }: { csrf: string; backend?: BackendInfo }) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [conversationTotal, setConversationTotal] = useState(0);
  const [conversationsHasMore, setConversationsHasMore] = useState(false);
  const [loadingMoreConversations, setLoadingMoreConversations] = useState(false);
  const [conversationsError, setConversationsError] = useState("");
  const [activeId, setActiveId] = useState("");
  const [title, setTitle] = useState("");
  const [messages, setMessages] = useState<ChatItem[]>([]);
  const [conversationError, setConversationError] = useState("");
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [draft, setDraft] = useState("");
  const [attachments, setAttachments] = useState<File[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [failedText, setFailedText] = useState("");
  const [pendingText, setPendingText] = useState("");
  const [expectReply, setExpectReply] = useState(false);
  const [evolutionPending, setEvolutionPending] = useState(false);
  const [healthOk, setHealthOk] = useState<boolean | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [systemOpen, setSystemOpen] = useState(false);
  const [evolutionOpen, setEvolutionOpen] = useState(false);
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const [approvalsError, setApprovalsError] = useState("");
  const [deciding, setDeciding] = useState<Record<string, boolean>>({});
  const serverOffset = useRef(0); // server clock - local clock, in ms

  const { models, selected, defaultModel, loading: modelsLoading, error: modelsError, setSelected } =
    useModelCatalog();
  const threadRef = useRef<HTMLDivElement | null>(null);
  const convScrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const composeRef = useRef(false);
  const stickToBottom = useRef(true);
  const pollBusy = useRef(false);
  const idleTicks = useRef(0);

  const modelPicker: ModelPickerState = {
    models,
    selected,
    defaultModel,
    loading: modelsLoading,
    error: modelsError,
    onChange: setSelected,
  };

  const CONVERSATION_PAGE = 50;

  const loadConversations = useCallback(async (reset = false) => {
    try {
      const result = await api.listConversations(0, CONVERSATION_PAGE);
      const first = Array.isArray(result.conversations) ? result.conversations : [];
      setConversations((prev) => {
        if (reset) return first;
        // Refresh keeps already-loaded older pages; first page order is
        // authoritative for the newest conversations.
        const firstIds = new Set(first.map((item) => item.conversation_id));
        const tail = prev.filter((item) => !firstIds.has(item.conversation_id));
        return [...first, ...tail];
      });
      setConversationTotal(Number(result.total) || 0);
      setConversationsHasMore(Boolean(result.has_more));
      setConversationsError("");
    } catch (err) {
      setConversationsError(errText(err));
    }
  }, []);

  useEffect(() => {
    setConversationsHasMore(conversations.length < conversationTotal);
  }, [conversationTotal, conversations.length]);

  const loadMoreConversations = useCallback(async () => {
    if (loadingMoreConversations || !conversationsHasMore) return;
    setLoadingMoreConversations(true);
    try {
      const result = await api.listConversations(conversations.length, CONVERSATION_PAGE);
      const next = Array.isArray(result.conversations) ? result.conversations : [];
      setConversations((prev) => {
        const seen = new Set(prev.map((item) => item.conversation_id));
        return [...prev, ...next.filter((item) => !seen.has(item.conversation_id))];
      });
      setConversationTotal(Number(result.total) || 0);
      setConversationsHasMore(Boolean(result.has_more));
      setConversationsError("");
    } catch (err) {
      setConversationsError(errText(err));
    } finally {
      setLoadingMoreConversations(false);
    }
  }, [conversations.length, conversationsHasMore, loadingMoreConversations]);

  const handleConversationScroll = useCallback(() => {
    const node = convScrollRef.current;
    if (!node || loadingMoreConversations || !conversationsHasMore) return;
    if (node.scrollHeight - node.scrollTop - node.clientHeight < 80) {
      void loadMoreConversations();
    }
  }, [conversationsHasMore, loadMoreConversations, loadingMoreConversations]);

  // Pending tool-call approvals.  GET /api/agent/turn blocks server-side while
  // one is pending, so this poll is independent of the conversation poll below.
  const refreshApprovals = useCallback(async () => {
    try {
      const result = await api.listApprovals();
      if (typeof result.server_time === "number") {
        serverOffset.current = result.server_time * 1000 - Date.now();
      }
      setApprovals(Array.isArray(result.approvals) ? result.approvals : []);
      setApprovalsError("");
    } catch (err) {
      setApprovalsError(errText(err));
    }
  }, []);

  const decideApproval = useCallback(
    async (approvalId: string, allow: boolean) => {
      setDeciding((prev) => ({ ...prev, [approvalId]: true }));
      try {
        await api.decideApproval(approvalId, allow, csrf);
        setApprovals((prev) => prev.filter((row) => row.approval_id !== approvalId));
        setApprovalsError("");
      } catch (err) {
        setApprovalsError(errText(err));
      } finally {
        setDeciding((prev) => {
          const next = { ...prev };
          delete next[approvalId];
          return next;
        });
      }
    },
    [csrf],
  );

  const refreshConversation = useCallback(async (conversationId: string) => {
    const raw = await api.getConversation(conversationId);
    setMessages(normalizeConversation(raw));
    setTitle(raw.title || "");
    setEvolutionPending(Boolean(raw.pending_evolution));
    setConversations((prev) =>
      prev.map((row) =>
        row.conversation_id === conversationId ? { ...row, title: raw.title || row.title } : row,
      ),
    );
    setConversationError("");
    return raw;
  }, []);

  const renameConversation = useCallback(
    async (item: ConversationSummary) => {
      const next = window.prompt("重命名对话", item.title || "新对话");
      const clean = String(next || "").trim();
      if (!clean || clean === item.title) return;
      try {
        const updated = await api.renameConversation(item.conversation_id, clean, csrf);
        setConversations((prev) =>
          prev.map((row) =>
            row.conversation_id === item.conversation_id
              ? { ...row, title: updated.title }
              : row,
          ),
        );
        if (activeId === item.conversation_id) setTitle(updated.title);
      } catch (err) {
        setSendError(errText(err));
      }
    },
    [activeId, csrf],
  );

  const newChat = useCallback(() => {
    setSidebarOpen(false);
    setActiveId("");
    setTitle("");
    setMessages([]);
    setConversationError("");
    setSendError("");
    setFailedText("");
    setPendingText("");
    setExpectReply(false);
    setEvolutionPending(false);
    setDraft("");
    setAttachments([]);
    textareaRef.current?.focus();
  }, []);

  const openConversation = useCallback(
    async (conversationId: string) => {
      setSidebarOpen(false);
      setActiveId(conversationId);
      setSendError("");
      setFailedText("");
      setPendingText("");
      setExpectReply(false);
      setLoadingConversation(true);
      setConversationError("");
      try {
        await refreshConversation(conversationId);
      } catch (err) {
        setMessages([]);
        setConversationError(errText(err));
      } finally {
        setLoadingConversation(false);
      }
    },
    [refreshConversation],
  );

  const submit = useCallback(
    async (raw: string, fromComposer: boolean) => {
      const pendingFiles = fromComposer ? attachments : [];
      const message = raw.trim() || (pendingFiles.length ? "请查看我上传的文件。" : "");
      if (!message || sending || !csrf) return;
      setSending(true);
      setSendError("");
      setFailedText("");
      setPendingText(message);
      setExpectReply(true);
      idleTicks.current = 0;
      stickToBottom.current = true;
      if (fromComposer) setDraft("");
      try {
        const result = await api.postTurn(
          {
            message,
            conversation_id: activeId || undefined,
            model: selected || undefined,
            files: pendingFiles.length ? pendingFiles : undefined,
          },
          csrf,
        );
        setActiveId(result.conversation_id);
        const raw = await api.getConversation(result.conversation_id);
        setMessages(normalizeConversation(raw));
        setTitle(raw.title || "");
        setConversationError("");
        setPendingText("");
        setExpectReply(false);
        if (fromComposer) setAttachments([]);
        void loadConversations();
      } catch (err) {
        setSendError(errText(err));
        setFailedText(message);
        setPendingText("");
        setExpectReply(false);
        if (fromComposer) setDraft(message);
      } finally {
        setSending(false);
      }
    },
    [activeId, attachments, csrf, loadConversations, selected, sending],
  );

  const retry = useCallback(
    (item: ChatItem) => {
      const index = messages.findIndex((row) => row.key === item.key);
      for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
        if (messages[cursor].role === "user") {
          void submit(messages[cursor].text, false);
          return;
        }
      }
    },
    [messages, submit],
  );

  useEffect(() => {
    void loadConversations();
    const refreshSidebar = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadConversations();
    }, 15000);
    let cancelled = false;
    api
      .healthz()
      .then((value) => {
        if (!cancelled) setHealthOk(!!value.ok);
      })
      .catch(() => {
        if (!cancelled) setHealthOk(false);
      });
    return () => {
      cancelled = true;
      window.clearInterval(refreshSidebar);
    };
  }, [loadConversations]);

  const needsPoll = useMemo(
    () => expectReply || evolutionPending || messages.some((item) => isPending(item)),
    [evolutionPending, expectReply, messages],
  );

  // One authoritative polling loop: GET /api/chat/<conv> every second while a
  // reply or a work job is pending.  New messages are appended by the server;
  // the UI only re-renders the list, it never rewrites old bubbles.
  useEffect(() => {
    if (!activeId) return;
    let cancelled = false;
    const tick = async () => {
      if (cancelled || pollBusy.current) return;
      pollBusy.current = true;
      try {
        const raw = await api.getConversation(activeId);
        if (cancelled) return;
        const next = normalizeConversation(raw);
        setMessages(next);
        setTitle(raw.title || "");
        setEvolutionPending(Boolean(raw.pending_evolution));
        setConversationError("");
        if (next.some((item) => item.role === "assistant")) setExpectReply(false);
        if (!next.some((item) => isPending(item))) {
          idleTicks.current = 0;
          void loadConversations();
        } else {
          idleTicks.current += 1;
          // Safety net for a monitor thread that died with a server restart:
          // ask the job directly, then force the bubble to finalize.
          if (idleTicks.current >= 10) {
            idleTicks.current = 0;
            const stuck = next.find(
              (item) =>
                item.kind === "work" &&
                item.work?.state === "running" &&
                !!item.work.job_id,
            );
            if (stuck?.work) {
              try {
                const result = await api.workResult(stuck.work.job_id);
                if (TERMINAL_WORK.has(String(result.status || ""))) {
                  await api.finalizeTurn(activeId, stuck.id, csrf);
                  const again = await api.getConversation(activeId);
                  if (!cancelled) setMessages(normalizeConversation(again));
                }
              } catch {
                /* transient: the next tick retries */
              }
            }
          }
        }
      } catch {
        /* transient error: the next tick retries */
      } finally {
        pollBusy.current = false;
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, needsPoll ? 1000 : 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeId, csrf, loadConversations, needsPoll]);

  // Poll the approval queue every second, but only while the tab is visible
  // (no point asking a hidden tab to confirm a tool call).
  useEffect(() => {
    const sync = async () => {
      if (document.visibilityState !== "visible") return;
      await refreshApprovals();
    };
    void sync();
    const timer = window.setInterval(() => {
      void sync();
    }, 1000);
    const onVisibility = () => {
      if (document.visibilityState === "visible") void sync();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refreshApprovals]);

  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 200)}px`;
  }, [draft]);

  const onComposerKeyDown = useCallback(
    (event: KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.key !== "Enter" || event.shiftKey) return;
      if (composeRef.current || event.nativeEvent.isComposing) return;
      event.preventDefault();
      void submit(draft, true);
    },
    [draft, submit],
  );

  const showEmpty = !activeId && messages.length === 0 && !loadingConversation;
  const pendingVisible =
    pendingText.length > 0 &&
    !messages.some((item) => item.role === "user" && item.text === pendingText);
  const thinkingVisible =
    (sending || expectReply) &&
    !messages.some((item) => item.role === "assistant" && isPending(item));

  return (
    <div className="app-shell">
      <AppTopBar
        onNewChat={newChat}
        onOpenSidebar={() => setSidebarOpen(true)}
        onOpenSystem={() => setSystemOpen(true)}
        onOpenEvolution={() => setEvolutionOpen(true)}
      />
      <div className="app-body">
        <aside className={"sidebar" + (sidebarOpen ? " open" : "")}>
          <div className="sidebar-head">
            <span className="sidebar-title">最近对话</span>
            <span className="sidebar-count">{conversationTotal || conversations.length}</span>
          </div>
          <div className="conv-scroll" ref={convScrollRef} onScroll={handleConversationScroll}>
            {conversationsError ? (
              <div className="conv-error">
                <p>对话列表读取失败：{conversationsError}</p>
                <button type="button" className="ghost" onClick={() => void loadConversations(true)}>
                  重试
                </button>
              </div>
            ) : conversations.length === 0 ? (
              <div className="conv-empty">还没有对话。发一条消息就会自动出现。</div>
            ) : (
              <>
              {conversations.map((item) => (
                <div
                  className={
                    "conv-item-row" + (item.conversation_id === activeId ? " active" : "")
                  }
                  key={item.conversation_id}
                >
                  <button
                    type="button"
                    className="conv-item"
                    onClick={() => void openConversation(item.conversation_id)}
                  >
                    {item.status === "running" && <span className="work-spinner" role="img" aria-label="运行中" />}
                    <span className="conv-row-title">{item.title || "新对话"}</span>
                    <time className="conv-row-time" dateTime={String(item.last_activity_at || item.updated_at || "")}>{fmtStamp(item.last_activity_at || item.updated_at)}</time>
                  </button>
                  <button
                    type="button"
                    className="conv-rename"
                    aria-label="重命名对话"
                    title="重命名对话"
                    onClick={(event) => {
                      event.stopPropagation();
                      void renameConversation(item);
                    }}
                  >
                    ✎
                  </button>
                </div>
              ))}
              {conversationsHasMore ? (
                <button
                  type="button"
                  className="ghost conv-load-more"
                  disabled={loadingMoreConversations}
                  onClick={() => void loadMoreConversations()}
                >
                  {loadingMoreConversations
                    ? "加载中…"
                    : `加载更多（剩余 ${Math.max(0, conversationTotal - conversations.length)}）`}
                </button>
              ) : null}
              </>
            )}
          </div>
          <div
            className="sidebar-foot"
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
            className="drawer-backdrop"
            aria-label="关闭对话列表"
            onClick={() => setSidebarOpen(false)}
          />
        ) : null}

        <main className="chat-main">
          <div className="conversation-bar">
            <div className="conversation-title">
              <h1>{title || (activeId ? "对话" : "新对话")}</h1>
            </div>
          </div>

          {approvals.length > 0 || approvalsError ? (
            <div className="approval-stack">
              {approvalsError ? (
                <div className="approval-error">审批队列读取失败：{approvalsError}</div>
              ) : null}
              {approvals.map((row) => {
                const serverNow = Date.now() + serverOffset.current;
                const remaining = Math.max(
                  0,
                  Math.ceil((row.expires_at * 1000 - serverNow) / 1000),
                );
                return (
                  <ApprovalCard
                    key={row.approval_id}
                    record={row}
                    remaining={remaining}
                    busy={!!deciding[row.approval_id]}
                    onDecide={(approvalId, allow) => void decideApproval(approvalId, allow)}
                  />
                );
              })}
            </div>
          ) : null}

          <div
            className="chat-thread"
            ref={threadRef}
            onScroll={() => {
              const element = threadRef.current;
              if (!element) return;
              stickToBottom.current =
                element.scrollHeight - element.scrollTop - element.clientHeight < 120;
            }}
          >
            <div className="thread-inner">
              {conversationError ? (
                <div className="thread-error">
                  <span>对话读取失败：{conversationError}</span>
                  {activeId ? (
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => void openConversation(activeId)}
                    >
                      重新读取
                    </button>
                  ) : null}
                </div>
              ) : null}

              {showEmpty ? (
                <EmptyState
                  onPick={(text) => {
                    setDraft(text);
                    textareaRef.current?.focus();
                  }}
                />
              ) : null}

              {loadingConversation && messages.length === 0 ? (
                <p className="thread-hint">正在读取对话…</p>
              ) : null}

              {activeId && !loadingConversation && messages.length === 0 && !pendingText ? (
                <p className="thread-hint">这个对话还没有消息。</p>
              ) : null}

              {messages.map((item) => (
                <MessageRow key={item.key} item={item} onRetry={() => retry(item)} />
              ))}

              {pendingVisible ? (
                <div className="msg-row user">
                  <div className="msg-stack">
                    <div className="bubble bubble-user is-pending">{pendingText}</div>
                    <div className="msg-meta">
                      <span className="msg-time">发送中…</span>
                    </div>
                  </div>
                </div>
              ) : null}

              {thinkingVisible ? (
                <div className="msg-row assistant">
                  <span className="msg-avatar">P</span>
                  <div className="msg-stack">
                    <div className="bubble bubble-assistant">
                      <span className="bubble-thinking">
                        <span className="thinking-dots">
                          <i />
                          <i />
                          <i />
                        </span>
                        正在判断该直接回答还是转成工作…
                      </span>
                    </div>
                  </div>
                </div>
              ) : null}
            </div>
          </div>

          <div className="chat-composer">
            <div className="composer-inner">
              {sendError ? (
                <div className="composer-error">
                  <span>发送失败：{sendError}</span>
                  {failedText ? (
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => void submit(failedText, false)}
                    >
                      重试
                    </button>
                  ) : null}
                </div>
              ) : null}
              <div className="composer-tools">
                <ModelSelect state={modelPicker} label="模型" />
                <button
                  type="button"
                  className="ghost attach-btn"
                  onClick={() => fileInputRef.current?.click()}
                  title="上传附件"
                >
                  附件
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  style={{ display: "none" }}
                  onChange={(event) => {
                    const picked = Array.from(event.target.files || []);
                    if (picked.length) setAttachments((prev) => [...prev, ...picked].slice(0, 5));
                    event.target.value = "";
                  }}
                />
                {modelsError ? (
                  <span className="composer-tip err">模型列表读取失败：{modelsError}</span>
                ) : null}
              </div>
              {attachments.length ? (
                <div className="attachment-chips">
                  {attachments.map((file, index) => (
                    <span className="attachment-chip" key={`${file.name}-${index}`}>
                      {file.name}
                      <button
                        type="button"
                        className="attachment-remove"
                        onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== index))}
                        title="移除"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              ) : null}
              <div className="composer-box">
                <textarea
                  ref={textareaRef}
                  value={draft}
                  rows={1}
                  placeholder="说你要做什么，例如：把最近三次实验的结论汇成一份报告。"
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={onComposerKeyDown}
                  onCompositionStart={() => {
                    composeRef.current = true;
                  }}
                  onCompositionEnd={() => {
                    composeRef.current = false;
                  }}
                />
                <div className="composer-bar">
                  <span className="composer-hint">Enter 发送 · Shift + Enter 换行</span>
                  <button
                    type="button"
                    className="send-btn"
                    disabled={sending || (!draft.trim() && attachments.length === 0)}
                    onClick={() => void submit(draft, true)}
                  >
                    {sending ? "发送中…" : "发送"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </main>
      </div>
      <SystemPanel open={systemOpen} onClose={() => setSystemOpen(false)} />
      <EvolutionPanel open={evolutionOpen} onClose={() => setEvolutionOpen(false)} csrf={csrf} />
    </div>
  );
}

export type { RawConversation };
