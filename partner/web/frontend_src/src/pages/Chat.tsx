import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { api } from "../lib/api";
import type { ConversationSummary, TurnConversation, TurnMessage } from "../lib/api";
import { currentStepLabel, formatBytes, formatElapsed, truncate } from "../lib/labels";
import { RichText } from "../lib/rich";
import { useModelCatalog } from "../lib/model";
import { StatusBadge } from "../components/StatusBadge";
import { PageNav } from "../components/TopBar";
import { fmtDateTime } from "../components/TimelineList";
import type { Page } from "../lib/views";

const TERMINAL_WORK = new Set(["completed", "failed", "cancelled", "blocked", "expired"]);
const EXAMPLES = [
  { title: "直接问", text: "帮我解释一下这个项目现在做到哪一步了。" },
  { title: "总结最近结果", text: "看一下最近的运行结果，用三句话总结给我。" },
  { title: "转成工作", text: "帮我跑一次完整的回归实验，完成后给我报告。" },
];

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function messageKey(message: TurnMessage, index: number): string {
  return message.message_id || `msg-${index}`;
}

// The backend rewrites a finished work bubble with "工作已完成…\n\n<summary>\n\n产物：\n- [name](url)".
// When the structured artifact list is present we render download buttons instead,
// so drop the duplicated markdown tail from the prose part.
function stripArtifactTail(text: string): string {
  const lines = String(text || "").split("\n");
  const kept = lines.filter(
    (line) =>
      line.trim() !== "产物：" && !/^\s*-\s*\[[^\]]+\]\([^)]*\)\s*$/.test(line),
  );
  return kept.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

function WorkBubble({
  message,
  onOpenWork,
}: {
  message: TurnMessage;
  onOpenWork: () => void;
}) {
  const status = String(message.status || "running");
  const running = status !== "done" && status !== "error";
  const error = status === "error";
  const progress = message.progress || null;
  const step = currentStepLabel(progress?.current_event_id);
  const elapsed = progress?.elapsed_seconds ?? null;
  const artifacts = message.artifacts || [];
  const bodyText = artifacts.length > 0 ? stripArtifactTail(message.text) : message.text;
  return (
    <div className={"work-card" + (error ? " failed" : "") + (running ? " running" : "")}>
      <div className="work-card-head">
        <span className="work-tag">工作</span>
        <span className="work-auto-note">自动转交</span>
        <StatusBadge status={running ? "running" : status} />
        {message.job_id ? (
          <code className="work-job-id" title={message.job_id}>
            {truncate(message.job_id, 18)}
          </code>
        ) : null}
        <a
          className="link-btn work-open"
          href="/work"
          onClick={(event) => {
            event.preventDefault();
            onOpenWork();
          }}
        >
          工作台 →
        </a>
      </div>
      {running ? (
        <div className="work-card-body">
          <p className="work-progress">
            <span className="thinking-dots">
              <i />
              <i />
              <i />
            </span>
            <span>
              正在执行{step ? "：" + step : "…"}
              {elapsed ? " · 已用时 " + formatElapsed(elapsed) : ""}
            </span>
          </p>
          {progress?.current_event_id ? (
            <p className="work-step-raw">当前事件：{progress.current_event_id}</p>
          ) : null}
          <p className="work-hint">完成后这里会直接显示报告摘要和产物下载链接。</p>
        </div>
      ) : (
        <div className="work-card-body">
          <RichText text={bodyText || (error ? "工作失败，没有返回内容。" : "")} className="work-summary" />
          {artifacts.length > 0 ? (
            <div className="work-artifacts">
              <span className="work-artifacts-title">产物（{artifacts.length}）</span>
              {artifacts.map((artifact, index) => (
                <a
                  key={artifact.artifact_id || `${artifact.name}-${index}`}
                  className="artifact-download work-artifact"
                  href={artifact.download_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  ↓ {artifact.name}
                  {artifact.size_bytes ? ` · ${formatBytes(artifact.size_bytes)}` : ""}
                </a>
              ))}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}

export function Chat({
  csrf,
  page,
  onNavigate,
}: {
  csrf: string;
  page: Page;
  onNavigate: (page: Page) => void;
}) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [convListError, setConvListError] = useState("");
  const [activeId, setActiveId] = useState("");
  const [conversation, setConversation] = useState<TurnConversation | null>(null);
  const [conversationError, setConversationError] = useState("");
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [pendingText, setPendingText] = useState("");
  const [healthOk, setHealthOk] = useState<boolean | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const pollBusy = useRef(false);
  const threadRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const stickToBottom = useRef(true);
  const { models, selected, defaultModel, loading: modelsLoading, error: modelsError, setSelected } =
    useModelCatalog();

  const messages = conversation?.messages || [];
  const needsPoll = useMemo(
    () =>
      !!activeId &&
      messages.some((message) => message.status === "thinking" || message.status === "running"),
    [activeId, messages],
  );

  const loadConversations = useCallback(async () => {
    try {
      const result = await api.listConversations();
      setConversations(Array.isArray(result.conversations) ? result.conversations : []);
      setConvListError("");
    } catch (err) {
      setConvListError(errText(err));
    }
  }, []);

  const refreshConversation = useCallback(async (conversationId: string) => {
    try {
      const value = await api.getTurnConversation(conversationId);
      setConversation(value);
      setConversationError("");
      return value;
    } catch (err) {
      setConversationError(errText(err));
      return null;
    }
  }, []);

  const openConversation = useCallback(
    async (conversationId: string) => {
      setSidebarOpen(false);
      setSendError("");
      setActiveId(conversationId);
      setLoadingConversation(true);
      setConversation(null);
      await refreshConversation(conversationId);
      setLoadingConversation(false);
    },
    [refreshConversation],
  );

  const newChat = useCallback(() => {
    setSidebarOpen(false);
    setActiveId("");
    setConversation(null);
    setConversationError("");
    setDraft("");
    setPendingText("");
    setSendError("");
    textareaRef.current?.focus();
  }, []);

  useEffect(() => {
    void loadConversations();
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
    };
  }, [loadConversations]);

  // Poll the one authoritative conversation endpoint while a reply is being
  // produced or a work job is running.  GET /api/chat/<conv> also lazily
  // finalizes work bubbles whose job already finished (restart-safe), and the
  // explicit finalize call below covers a monitor thread that died.
  useEffect(() => {
    if (!needsPoll || !activeId) return;
    let cancelled = false;
    const tick = async () => {
      if (pollBusy.current || cancelled) return;
      pollBusy.current = true;
      try {
        const value = await refreshConversation(activeId);
        if (cancelled || !value) return;
        const stuck = value.messages.find(
          (message) =>
            message.role === "assistant" &&
            message.kind === "work" &&
            message.status === "running" &&
            !!message.job_id,
        );
        if (stuck?.job_id) {
          const result = await api.workResult(stuck.job_id);
          if (TERMINAL_WORK.has(String(result.status || ""))) {
            await api.finalizeTurn(activeId, stuck.message_id, csrf);
            await refreshConversation(activeId);
          }
        }
        if (!value.messages.some((msg) => msg.status === "thinking" || msg.status === "running")) {
          void loadConversations();
        }
      } catch {
        /* transient error: the next tick retries */
      } finally {
        pollBusy.current = false;
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeId, csrf, loadConversations, needsPoll, refreshConversation]);

  useEffect(() => {
    const element = threadRef.current;
    if (element && stickToBottom.current) element.scrollTop = element.scrollHeight;
  }, [conversation?.messages, pendingText]);

  const send = useCallback(async () => {
    const text = draft.trim();
    if (!text || sending || !csrf) return;
    setSending(true);
    setSendError("");
    setPendingText(text);
    setDraft("");
    stickToBottom.current = true;
    try {
      const result = await api.postTurn(
        {
          message: text,
          conversation_id: activeId || undefined,
          model: selected || undefined,
        },
        csrf,
      );
      setActiveId(result.conversation_id);
      await refreshConversation(result.conversation_id);
      setPendingText("");
      void loadConversations();
    } catch (err) {
      setSendError(errText(err));
      setDraft(text);
      setPendingText("");
    } finally {
      setSending(false);
    }
  }, [activeId, csrf, draft, loadConversations, refreshConversation, selected, sending]);

  const onComposerKeyDown = useCallback(
    (event: KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
        event.preventDefault();
        void send();
      }
    },
    [send],
  );

  const title = conversation?.title || (activeId ? "对话" : "新对话");
  const selectedLabel =
    models.find((row) => row.model === selected)?.label || selected || defaultModel || "默认模型";

  return (
    <div className="chat-app">
      <aside className={"chat-sidebar" + (sidebarOpen ? " open" : "")}>
        <div className="sidebar-brand">
          <span className="brand-mark">P</span>
          <div className="sidebar-brand-copy">
            <strong>Partner</strong>
            <small>对话 · 自动判断</small>
          </div>
        </div>
        <button type="button" className="btn-new" onClick={newChat}>
          ＋ 新对话
        </button>
        <div className="conv-scroll">
          <div className="conv-group-label">最近对话</div>
          {convListError ? (
            <div className="conv-error">
              <p>对话列表读取失败：{convListError}</p>
              <button type="button" className="ghost" onClick={() => void loadConversations()}>
                重试
              </button>
            </div>
          ) : conversations.length === 0 ? (
            <div className="conv-empty">还没有对话。发一条消息就会自动开始。</div>
          ) : (
            conversations.map((item) => (
              <button
                type="button"
                key={item.conversation_id}
                className={"conv-item" + (item.conversation_id === activeId ? " active" : "")}
                onClick={() => void openConversation(item.conversation_id)}
              >
                <div className="conv-item-head">
                  <strong>{item.title || "未命名对话"}</strong>
                  <time>{fmtDateTime(item.updated_at)}</time>
                </div>
                <div className="conv-item-last">{truncate(item.last_message || "（空）", 40)}</div>
              </button>
            ))
          )}
        </div>
        <div className="sidebar-foot">
          <span className={"status-dot" + (healthOk === false ? " off" : "")} />
          <span>服务{healthOk === null ? "连接中" : healthOk ? "正常" : "异常"}</span>
          <span className="model-chip" title={selectedLabel}>
            {modelsLoading ? "加载模型…" : selectedLabel}
          </span>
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

      <div className="chat-main">
        <header className="chat-header">
          <button
            type="button"
            className="menu-btn"
            aria-label="打开对话列表"
            onClick={() => setSidebarOpen(true)}
          >
            ☰
          </button>
          <div className="header-title">
            <h1>{title}</h1>
            <small>自动判断：能答的直接答，需要动手的自动转成工作</small>
          </div>
          <div className="header-actions">
            <PageNav page={page} onNavigate={onNavigate} />
            <button type="button" className="ghost chat-new-btn" onClick={newChat}>
              ＋ 新对话
            </button>
          </div>
        </header>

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

            {!activeId && messages.length === 0 ? (
              <div className="chat-empty">
                <div className="chat-empty-mark">P</div>
                <h2>直接说你要做什么</h2>
                <p>
                  不用选「对话」还是「工作」。发一条消息后 Partner 会自己判断：能直接回答的直接答；
                  需要多步执行的自动转成一个工作，完成后把报告摘要和产物下载链接贴回这条气泡里。
                </p>
                <div className="chat-empty-hints">
                  <span className="auto-chip">自动判断</span>
                  <span>常规问答</span>
                  <span>调研 / 分析</span>
                  <span>实验 / 报告</span>
                </div>
                <div className="example-grid">
                  {EXAMPLES.map((example) => (
                    <button
                      type="button"
                      key={example.title}
                      className="example-card"
                      onClick={() => {
                        setDraft(example.text);
                        textareaRef.current?.focus();
                      }}
                    >
                      <strong>{example.title}</strong>
                      <span>{example.text}</span>
                    </button>
                  ))}
                </div>
              </div>
            ) : null}

            {loadingConversation && messages.length === 0 ? (
              <p className="thread-hint">正在读取对话…</p>
            ) : null}

            {messages.map((message, index) =>
              message.role === "user" ? (
                <div className="msg-row user" key={messageKey(message, index)}>
                  <div className="msg-stack">
                    <div className="bubble bubble-user">{message.text}</div>
                    <div className="msg-meta">
                      <span className="msg-time">{fmtDateTime(message.ts)}</span>
                    </div>
                  </div>
                </div>
              ) : message.kind === "work" ? (
                <div className="msg-row assistant" key={messageKey(message, index)}>
                  <span className="msg-avatar work-avatar">工</span>
                  <div className="msg-stack">
                    <WorkBubble message={message} onOpenWork={() => onNavigate("work")} />
                    <div className="msg-meta">
                      <span className="msg-time">{fmtDateTime(message.ts)}</span>
                      {message.status === "error" ? <span className="err">工作失败</span> : null}
                    </div>
                  </div>
                </div>
              ) : (
                <div className="msg-row assistant" key={messageKey(message, index)}>
                  <span className="msg-avatar">P</span>
                  <div className="msg-stack">
                    {message.status === "thinking" ? (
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
                          "bubble bubble-assistant" +
                          (message.status === "error" ? " is-error" : "")
                        }
                      >
                        <RichText text={message.text || "（没有内容）"} />
                      </div>
                    )}
                    <div className="msg-meta">
                      <span className="msg-time">{fmtDateTime(message.ts)}</span>
                      {message.status === "error" ? <span className="err">回答失败</span> : null}
                    </div>
                  </div>
                </div>
              ),
            )}

            {pendingText ? (
              <div className="msg-row user">
                <div className="msg-stack">
                  <div className="bubble bubble-user">{pendingText}</div>
                  <div className="msg-meta">
                    <span className="msg-time">发送中…</span>
                  </div>
                </div>
              </div>
            ) : null}

            {sending ? (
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
          <div className="chat-composer-inner">
            {sendError ? (
              <div className="thread-error">
                <span>发送失败：{sendError}</span>
                <button type="button" className="ghost" onClick={() => void send()}>
                  重试
                </button>
              </div>
            ) : null}
            <div className="composer-modes">
              <div className="model-picker">
                <span>模型</span>
                <select
                  aria-label="选择模型"
                  value={selected}
                  disabled={modelsLoading || models.length === 0}
                  onChange={(event) => setSelected(event.target.value)}
                >
                  {models.length === 0 ? (
                    <option value={selected}>{modelsLoading ? "加载中…" : "默认模型"}</option>
                  ) : (
                    models.map((row) => (
                      <option key={row.id} value={row.model} disabled={row.model !== defaultModel}>
                        {row.label || row.model}
                        {row.model !== defaultModel ? "（预留）" : ""}
                      </option>
                    ))
                  )}
                </select>
              </div>
              <span className="mode-tip">
                {modelsError ? `模型列表读取失败：${modelsError}` : "自动判断模式，不需要手动切换对话 / 工作。"}
              </span>
            </div>
            <div className="chat-composer-box">
              <textarea
                ref={textareaRef}
                value={draft}
                rows={1}
                placeholder="说你要做什么，例如：把最近三次实验的结论汇成一份报告。"
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onComposerKeyDown}
              />
              <div className="chat-composer-bar">
                <span className="composer-hint">Enter 发送 · Shift+Enter 换行 · 模型仅影响本次对话</span>
                <button
                  type="button"
                  className="send-btn"
                  disabled={sending || !draft.trim()}
                  onClick={() => void send()}
                >
                  {sending ? "发送中…" : "发送"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
