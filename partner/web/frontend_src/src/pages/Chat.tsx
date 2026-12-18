// The single page of the console: conversation list + bubble thread + composer.
// One user message goes to POST /api/turn; the backend decides chat vs. work.
// While anything is pending the page polls GET /api/chat/<conv> once per second
// and replaces the message list by id — existing bubbles are never rewritten in
// place, and work bubbles keep their own expand state across polls.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { ModelSelect } from "../components/ModelSelect";
import type { ModelPickerState } from "../components/ModelSelect";
import { ApiSettings } from "../components/ApiSettings";
import { ImageViewer } from "../components/ImageViewer";
import type { ImageViewerState } from "../components/ImageViewer";
import { WorkBubble } from "../components/WorkBubble";
import { ApprovalDock } from "../components/ApprovalDock";
import type { CuaRuntime } from "../components/WorkBubble";
import { api } from "../lib/api";
import type { ApprovalRecord, ConversationSummary, CuaAction, CuaEvent, RawConversation } from "../lib/api";
import { fmtClock } from "../lib/labels";
import { useModelCatalog } from "../lib/model";
import {
  applyLiveCua,
  bubbleCopyText,
  isPending,
  makePendingBubble,
  normalizeConversation,
  TERMINAL_WORK,
} from "../lib/turn";
import type { ChatItem } from "../lib/turn";
import { useShellBridge } from "../lib/chatBridge";
import { displayConversationTitle } from "../lib/turn";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const CUA_APPROVAL_MODE_KEY = "partner.cuaApprovalMode";
type CuaApprovalMode = "manual" | "auto";

function readCuaApprovalMode(): CuaApprovalMode {
  try {
    return window.localStorage.getItem(CUA_APPROVAL_MODE_KEY) === "auto" ? "auto" : "manual";
  } catch {
    return "manual";
  }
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

function UserAvatar() {
  return <span className="msg-avatar user-avatar" aria-label="我">I</span>;
}

function fmtSize(bytes: number): string {
  if (!bytes || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export interface CuaContext {
  actions: CuaAction[];
  approvals: CuaAction[];
  events: CuaEvent[];
  serverOffset: number;
  deciding: Record<string, boolean>;
  error: string;
  onDecide: (actionId: string, allow: boolean, reason: string) => void;
  onOpenImage: (src: string, alt: string, name?: string) => void;
}

export function MessageRow({ item, onRetry, cua }: { item: ChatItem; onRetry: () => void; cua: CuaContext }) {
  if (item.role === "user") {
    const files = item.attachments || [];
    const attachmentNodes = files.length ? (
      <div className="bubble-attachments">
        {files.map((file, index) =>
          file.is_image ? (
            <button
              key={`${file.url}-${index}`}
              type="button"
              className="attach-thumb"
              title={`点开查看 ${file.name}`}
              aria-label={`点开查看图片 ${file.name}`}
              onClick={() => cua.onOpenImage(file.url, file.name, file.name)}
            >
              <img src={file.url} alt={file.name} loading="lazy" />
            </button>
          ) : (
            <a
              key={`${file.url}-${index}`}
              className="attach-file"
              href={file.url}
              download={file.name}
              target="_blank"
              rel="noreferrer"
              title={`下载 ${file.name}`}
            >
              <span aria-hidden="true">📎</span>
              <span className="attach-file-name">{file.name}</span>
              <span className="attach-file-size">{fmtSize(file.size)}</span>
            </a>
          ),
        )}
      </div>
    ) : null;
    return (
      <div className="msg-row user" data-bubble-id={item.message_id}>
        <div className="msg-stack">
          <div className="bubble bubble-user">
            {item.final_text ? <div className="bubble-user-text">{item.final_text}</div> : null}
            {attachmentNodes}
          </div>
          <div className="msg-meta">
            <span className="msg-time">{fmtClock(item.ts)}</span>
            <CopyBubbleButton text={bubbleCopyText(item)} />
          </div>
        </div>
        <UserAvatar />
      </div>
    );
  }

  // ONE assistant path: the unified BubbleView (live CUA approvals/actions are
  // overlaid onto bubble.cua by session label cua:<message_id>, never via old
  // extra branches or a separate CUA panel).
  const bubble = applyLiveCua(item, { actions: cua.actions, approvals: cua.approvals }, item.message_id);
  // Scope audit events to the actions that belong to THIS bubble; a global
  // /api/cua/events tail must not leak another conversation's CUA history.
  const cuaIds = new Set(
    [...(bubble.cua?.actions || []), ...(bubble.cua?.approvals || [])].map((row) => String(row.action_id || "")),
  );
  const runtime: CuaRuntime = {
    events: cua.events.filter((event) => !event.action_id || cuaIds.has(String(event.action_id))),
    serverOffset: cua.serverOffset,
    deciding: cua.deciding,
    error: cua.error,
    onDecide: cua.onDecide,
    onOpenImage: cua.onOpenImage,
  };
  return (
    <div className="msg-row assistant" data-bubble-id={item.message_id}>
      <span className="msg-avatar" aria-hidden="true">P</span>
      <div className="msg-stack">
        <WorkBubble bubble={bubble} onRetry={onRetry} onOpenImage={cua.onOpenImage} cua={runtime} />
        <div className="msg-meta">
          <span className="msg-time">{fmtClock(item.ts)}</span>
          <CopyBubbleButton text={bubbleCopyText(bubble)} />
        </div>
      </div>
    </div>
  );
}

function EmptyState() {
  return (
    <div className="chat-empty">
      <div className="empty-mark">
        <span className="empty-mark-art" aria-hidden="true" />
      </div>
    </div>
  );
}

export function Chat({ csrf }: { csrf: string }) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [conversationTotal, setConversationTotal] = useState(0);
  const [conversationsHasMore, setConversationsHasMore] = useState(false);
  const [loadingMoreConversations, setLoadingMoreConversations] = useState(false);
  const [conversationsError, setConversationsError] = useState("");
  const [conversationsLoading, setConversationsLoading] = useState(true);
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
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const shellBridge = useShellBridge();
  const [approvalsError, setApprovalsError] = useState("");
  const [deciding, setDeciding] = useState<Record<string, boolean>>({});
  const [cuaApprovals, setCuaApprovals] = useState<CuaAction[]>([]);
  const [cuaApprovalMode, setCuaApprovalMode] = useState<CuaApprovalMode>(() => readCuaApprovalMode());
  const [cuaActions, setCuaActions] = useState<CuaAction[]>([]);
  const [cuaEvents, setCuaEvents] = useState<CuaEvent[]>([]);
  const [cuaError, setCuaError] = useState("");
  const [cuaDeciding, setCuaDeciding] = useState<Record<string, boolean>>({});
  const [cuaServerOffset, setCuaServerOffset] = useState(0);
  const [viewer, setViewer] = useState<ImageViewerState | null>(null);
  const [apiSettingsOpen, setApiSettingsOpen] = useState(false);
  const serverOffset = useRef(0); // server clock - local clock, in ms

  const {
    models,
    selected,
    defaultModel,
    loading: modelsLoading,
    error: modelsError,
    setSelected,
    reload: reloadModels,
  } = useModelCatalog();
  const threadRef = useRef<HTMLDivElement | null>(null);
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
    } finally {
      setConversationsLoading(false);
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

  // Approval mode is a per-browser preference; sent with every /api/turn.
  useEffect(() => {
    try {
      window.localStorage.setItem(CUA_APPROVAL_MODE_KEY, cuaApprovalMode);
    } catch {
      // localStorage may be unavailable (private mode); keep the in-memory choice.
    }
  }, [cuaApprovalMode]);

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

  // Computer Use: poll status; when enabled, poll pending approvals, recent
  // actions and audit events for the in-page approval cards + screenshot preview.
  const refreshCua = useCallback(async () => {
    try {
      const status = await api.cuaStatus();
      const enabled = Boolean(status.enabled);
      if (!enabled) {
        setCuaApprovals([]);
        setCuaActions([]);
        setCuaEvents([]);
        setCuaError("");
        return;
      }
      const [approvalResult, actionResult, eventResult] = await Promise.all([
        api.cuaApprovals(),
        api.cuaActions(40),
        api.cuaEvents(20),
      ]);
      if (typeof approvalResult.server_time === "number") {
        setCuaServerOffset(approvalResult.server_time * 1000 - Date.now());
      }
      setCuaApprovals(Array.isArray(approvalResult.approvals) ? approvalResult.approvals : []);
      setCuaActions(Array.isArray(actionResult.actions) ? actionResult.actions : []);
      setCuaEvents(Array.isArray(eventResult.events) ? eventResult.events : []);
      setCuaError("");
    } catch (err) {
      setCuaError(errText(err));
    }
  }, []);

  const decideCua = useCallback(
    async (actionId: string, allow: boolean, reason: string) => {
      setCuaDeciding((prev) => ({ ...prev, [actionId]: true }));
      try {
        await api.decideCuaApproval(actionId, allow, reason, csrf);
        setCuaApprovals((prev) => prev.filter((row) => row.action_id !== actionId));
        setCuaError("");
        await refreshCua();
      } catch (err) {
        setCuaError(errText(err));
      } finally {
        setCuaDeciding((prev) => {
          const next = { ...prev };
          delete next[actionId];
          return next;
        });
      }
    },
    [csrf, refreshCua],
  );

  const openImage = useCallback((src: string, alt: string, name?: string) => {
    setViewer({ src, alt, name: name || alt });
  }, []);

  const cuaContext = useMemo<CuaContext>(
    () => ({
      actions: cuaActions,
      approvals: cuaApprovals,
      events: cuaEvents,
      serverOffset: cuaServerOffset,
      deciding: cuaDeciding,
      error: cuaError,
      onDecide: (actionId: string, allow: boolean, reason: string) =>
        void decideCua(actionId, allow, reason),
      onOpenImage: openImage,
    }),
    [
      cuaActions,
      cuaApprovals,
      cuaEvents,
      cuaServerOffset,
      cuaDeciding,
      cuaError,
      decideCua,
      openImage,
    ],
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

  // Publish sidebar snapshot + actions for the fixed shell sidebar.  Chat keeps
  // owning all conversation state; the shell only renders and calls back.
  useEffect(() => {
    if (!shellBridge) return;
    shellBridge.register(
      {
        conversations,
        total: conversationTotal,
        hasMore: conversationsHasMore,
        loadingMore: loadingMoreConversations,
        loading: conversationsLoading,
        error: conversationsError,
        activeId,
      },
      {
        newChat,
        open: (conversationId: string) => {
          void openConversation(conversationId);
        },
        rename: (item: ConversationSummary) => {
          void renameConversation(item);
        },
        loadMore: () => {
          void loadMoreConversations();
        },
        retry: () => {
          void loadConversations(true);
        },
      },
    );
  }, [
    shellBridge,
    conversations,
    conversationTotal,
    conversationsHasMore,
    loadingMoreConversations,
    conversationsLoading,
    conversationsError,
    activeId,
    newChat,
    openConversation,
    renameConversation,
    loadMoreConversations,
    loadConversations,
  ]);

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
            cua_approval_mode: cuaApprovalMode,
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
    [activeId, attachments, csrf, cuaApprovalMode, loadConversations, selected, sending],
  );

  const retry = useCallback(
    (item: ChatItem) => {
      const index = messages.findIndex((row) => row.key === item.key);
      for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
        if (messages[cursor].role === "user") {
          void submit(messages[cursor].final_text, false);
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
    }, 30000);
    // A dropped connection (tunnel blip / laptop sleep) must heal by itself:
    // reload the list as soon as the page is visible or the network is back.
    const onVisible = () => {
      if (document.visibilityState === "visible") void loadConversations();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onVisible);
    return () => {
      window.clearInterval(refreshSidebar);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onVisible);
    };
  }, [loadConversations]);

  // While the sidebar error is showing, retry quickly (5s) instead of waiting
  // for the 30s refresh: the list heals as soon as the server is reachable.
  useEffect(() => {
    if (!conversationsError) return;
    const retrySidebar = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadConversations();
    }, 5000);
    return () => window.clearInterval(retrySidebar);
  }, [conversationsError, loadConversations]);

  const needsPoll = useMemo(
    () => expectReply || evolutionPending || messages.some((item) => isPending(item)),
    [evolutionPending, expectReply, messages],
  );

  // 设置 → API 配置（内嵌）保存后刷新模型选择器；页面不重载、设置视图保持不动。
  useEffect(() => {
    const onSaved = () => {
      void reloadModels();
    };
    window.addEventListener("partner:api-config-saved", onSaved);
    return () => window.removeEventListener("partner:api-config-saved", onSaved);
  }, [reloadModels]);

  // 轮询在空闲时保持收敛：只有在真的有事情发生时（回复/任务在跑、有待审批）
  // 才每秒快轮询；否则放慢到 6–10 秒，避免一个开着的页面把服务端拖满。
  const pollFast = useMemo(
    () =>
      needsPoll ||
      approvals.length > 0 ||
      cuaApprovals.length > 0 ||
      cuaActions.some((row) => ["pending", "approved", "running"].includes(String(row.status || "").toLowerCase())),
    [approvals, cuaActions, cuaApprovals, needsPoll],
  );

  // One authoritative polling loop: GET /api/chat/<conv> every second while a
  // reply or a work job is pending.  New messages are appended by the server;
  // the UI only re-renders the list, it never rewrites old bubbles.
  useEffect(() => {
    if (!activeId) return;
    let cancelled = false;
    const tick = async () => {
      if (cancelled || pollBusy.current || document.visibilityState !== "visible") return;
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
                item.role === "assistant" &&
                item.status === "running" &&
                !!item.job_id,
            );
            if (stuck) {
              try {
                const result = await api.workResult(stuck.job_id);
                if (TERMINAL_WORK.has(String(result.status || ""))) {
                  await api.finalizeTurn(activeId, stuck.message_id, csrf);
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
    }, needsPoll ? 1000 : 6000);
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
    }, pollFast ? 1500 : 10000);
    const onVisibility = () => {
      if (document.visibilityState === "visible") void sync();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [pollFast, refreshApprovals]);

  useEffect(() => {
    const sync = async () => {
      if (document.visibilityState !== "visible") return;
      await refreshCua();
    };
    void sync();
    const timer = window.setInterval(() => {
      void sync();
    }, pollFast ? 1500 : 10000);
    const onVisibility = () => {
      if (document.visibilityState === "visible") void sync();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [pollFast, refreshCua]);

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

  const showEmpty = !activeId && messages.length === 0 && !loadingConversation && !sending && !pendingText;
  const pendingVisible =
    pendingText.length > 0 &&
    !messages.some((item) => item.role === "user" && item.final_text === pendingText);
  const thinkingVisible =
    (sending || expectReply) &&
    !messages.some((item) => item.role === "assistant" && isPending(item));
  const pendingBubble = useMemo(() => makePendingBubble(pendingText), [pendingText]);

  return (
    <>
      <main className="chat-main">
          <div className="conversation-bar">
            <div className="conversation-title">
              <h1 title={title || ""}>{displayConversationTitle(title || (activeId ? "对话" : "新对话"))}</h1>
            </div>
          </div>

          <div className={"chat-thread" + (showEmpty ? " is-empty" : "")}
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
                <EmptyState />
              ) : null}

              {loadingConversation && messages.length === 0 ? (
                <p className="thread-hint">正在读取对话…</p>
              ) : null}

              {activeId && !loadingConversation && messages.length === 0 && !pendingText ? (
                <p className="thread-hint">这个对话还没有消息。</p>
              ) : null}

              {messages.map((item) => (
                <MessageRow
                  key={item.key}
                  item={item}
                  onRetry={() => retry(item)}
                  cua={cuaContext}
                />
              ))}

              {pendingVisible ? (
                <div className="msg-row user">
                  <div className="msg-stack">
                    <div className="bubble bubble-user is-pending">{pendingText}</div>
                    <div className="msg-meta">
                      <span className="msg-time">发送中…</span>
                    </div>
                  </div>
                  <UserAvatar />
                </div>
              ) : null}

              {thinkingVisible ? (
                <div className="msg-row assistant">
                  <span className="msg-avatar">P</span>
                  <div className="msg-stack">
                    <WorkBubble bubble={pendingBubble} cua={cuaContext} />
                  </div>
                </div>
              ) : null}
            </div>
          </div>

          <ApprovalDock
            approvals={approvals}
            approvalsError={approvalsError}
            serverOffsetMs={serverOffset.current}
            deciding={deciding}
            onDecideApproval={(approvalId, allow) => void decideApproval(approvalId, allow)}
            cuaApprovals={cuaApprovals}
            cuaServerOffsetMs={cuaServerOffset}
            cuaDeciding={cuaDeciding}
            cuaError={cuaError}
            onDecideCua={(actionId, allow, reason) => void decideCua(actionId, allow, reason)}
          />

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
                {modelsError ? (
                  <span className="composer-tip err">模型列表读取失败：{modelsError}</span>
                ) : null}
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
                  rows={2}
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
                <div
                  className="cua-approval-mode"
                  data-testid="cua-approval-mode"
                  role="radiogroup"
                  aria-label="电脑操作审批模式"
                  title="电脑操作审批方式：手动审批会在输入框上方等待你允许/拒绝；自动审批会自动允许每个动作并记录 decided_by=auto"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={cuaApprovalMode === "manual"}
                    aria-pressed={cuaApprovalMode === "manual"}
                    data-testid="cua-approval-mode-manual"
                    className={"cua-approval-mode-btn" + (cuaApprovalMode === "manual" ? " is-active" : "")}
                    onClick={() => setCuaApprovalMode("manual")}
                  >
                    手动审批
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={cuaApprovalMode === "auto"}
                    aria-pressed={cuaApprovalMode === "auto"}
                    data-testid="cua-approval-mode-auto"
                    className={"cua-approval-mode-btn" + (cuaApprovalMode === "auto" ? " is-active" : "")}
                    onClick={() => setCuaApprovalMode("auto")}
                  >
                    自动审批
                  </button>
                </div>
                  <button
                    type="button"
                    className="ghost api-settings-btn"
                    data-testid="open-api-settings"
                    title="填写或修改 API 配置（保存到 config/api.json，密钥不回显）"
                    onClick={() => setApiSettingsOpen(true)}
                  >
                    API 设置
                  </button>
                  <ModelSelect state={modelPicker} label="模型" />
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
      {viewer ? <ImageViewer image={viewer} onClose={() => setViewer(null)} /> : null}
      {apiSettingsOpen ? (
        <ApiSettings
          csrf={csrf}
          onClose={() => setApiSettingsOpen(false)}
          onSaved={reloadModels}
        />
      ) : null}
    </>
  );
}

export type { RawConversation };
