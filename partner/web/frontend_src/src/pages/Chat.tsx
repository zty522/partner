import { useCallback, useEffect, useRef, useState } from "react";
import { api, ChatMessage, ConversationSummary } from "../lib/api";

type Retry = { mode: "submit" | "poll"; text: string; conversation: string };

type Extra =
  | { id: string; kind: "user"; text: string; ts: number; sticky?: boolean }
  | { id: string; kind: "assistant"; text: string; ts: number; sticky: true }
  | { id: string; kind: "thinking"; text: string; ts: number; sticky?: false }
  | {
      id: string;
      kind: "system";
      text: string;
      ts: number;
      tone: "info" | "success" | "error";
      sticky: boolean;
      retry?: Retry;
    };

const PENDING_STATUSES = new Set(["thinking", "pending", "queued", "running", "dispatched", "assigned"]);
const TERMINAL_JOB_STATUSES = new Set(["completed", "failed", "cancelled"]);
const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  waiting: "等待中",
  assigned: "已分配",
  dispatched: "已派发",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  paused: "已暂停",
};

let localIdSeed = 0;
function nextLocalId(): string {
  localIdSeed += 1;
  return "local-" + localIdSeed;
}

// crypto.randomUUID only exists in secure contexts (https/localhost); plain
// http access through a tunnel/LAN address must still be able to submit.
function makeRequestId(): string {
  const cryptoObj = typeof crypto !== "undefined" ? crypto : undefined;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
}

function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

function parseTs(value: string | number | null | undefined): number {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value > 1e12 ? value : value * 1000;
  }
  if (typeof value === "string" && value.trim()) {
    const numeric = Number(value);
    if (Number.isFinite(numeric) && numeric > 0) {
      return numeric > 1e12 ? numeric : numeric * 1000;
    }
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) return parsed;
  }
  return 0;
}

function fmtClock(ts: number): string {
  if (!ts) return "";
  const date = new Date(ts);
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  if (sameDay) return `${hh}:${mm}`;
  return `${date.getMonth() + 1}/${date.getDate()} ${hh}:${mm}`;
}

function fmtRelative(ts: number): string {
  if (!ts) return "";
  const diff = Date.now() - ts;
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return fmtClock(ts);
  return fmtClock(ts);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function jobLabel(status: string): string {
  return JOB_STATUS_LABELS[status] || status || "处理中";
}

function assistantExtra(text: string): Extra {
  return { id: nextLocalId(), kind: "assistant", text, ts: Date.now(), sticky: true };
}

function thinkingExtra(text: string): Extra {
  return { id: nextLocalId(), kind: "thinking", text, ts: Date.now() };
}

function systemExtra(
  text: string,
  tone: "info" | "success" | "error",
  sticky: boolean,
  retry?: Retry,
): Extra {
  return { id: nextLocalId(), kind: "system", text, ts: Date.now(), tone, sticky, retry };
}

function ServerBubble({ message }: { message: ChatMessage }) {
  const role = message.role === "user" ? "user" : message.role === "assistant" ? "assistant" : "system";
  const text = typeof message.text === "string" ? message.text : "";
  const status = typeof message.status === "string" ? message.status : "";
  if (role === "system") {
    return <div className="chat-system">{text || "（系统消息）"}</div>;
  }
  if (role === "assistant" && !text.trim() && (!status || PENDING_STATUSES.has(status))) {
    return (
      <div className="chat-row assistant">
        <div className="bubble assistant-bubble thinking-bubble">
          <span className="thinking-dots"><i /><i /><i /></span> 思考中…
        </div>
      </div>
    );
  }
  if (!text.trim()) return null;
  return (
    <div className={`chat-row ${role}`}>
      <div className={`bubble ${role === "user" ? "user-bubble" : "assistant-bubble"}`}>
        <p>{text}</p>
        <time>{fmtClock(parseTs(message.ts))}</time>
      </div>
    </div>
  );
}

function ExtraBubble({ extra, onRetry }: { extra: Extra; onRetry: (extra: Extra) => void }) {
  if (extra.kind === "user") {
    return (
      <div className="chat-row user">
        <div className="bubble user-bubble">
          <p>{extra.text}</p>
          <time>{fmtClock(extra.ts)}</time>
        </div>
      </div>
    );
  }
  if (extra.kind === "assistant") {
    return (
      <div className="chat-row assistant">
        <div className="bubble assistant-bubble">
          <p>{extra.text}</p>
          <time>{fmtClock(extra.ts)}</time>
        </div>
      </div>
    );
  }
  if (extra.kind === "thinking") {
    return (
      <div className="chat-row assistant">
        <div className="bubble assistant-bubble thinking-bubble">
          <span className="thinking-dots"><i /><i /><i /></span> {extra.text}
        </div>
      </div>
    );
  }
  return (
    <div className={`chat-system system-${extra.tone}`}>
      <span>{extra.text}</span>
      {extra.retry && (
        <button className="ghost chat-retry" onClick={() => onRetry(extra)}>重试</button>
      )}
    </div>
  );
}

export function Chat({ csrf }: { csrf?: string }) {
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null);
  const [convListError, setConvListError] = useState<string | null>(null);
  const [activeConversation, setActiveConversation] = useState("");
  const [serverMessages, setServerMessages] = useState<ChatMessage[]>([]);
  const [extras, setExtras] = useState<Extra[]>([]);
  const [convLoading, setConvLoading] = useState(false);
  const [convError, setConvError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [deepMode, setDeepMode] = useState(false);
  const [sending, setSending] = useState(false);

  const mountedRef = useRef(true);
  const activeConvRef = useRef("");
  const chatSeqRef = useRef(0);
  const deepSeqRef = useRef(0);
  const loadTokenRef = useRef(0);
  const autoSelectedRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const refreshConversations = useCallback(async (autoSelect: boolean) => {
    try {
      const result = await api.listConversations();
      if (!mountedRef.current) return;
      const list = Array.isArray(result.conversations) ? result.conversations : [];
      setConversations(list);
      setConvListError(null);
      if (autoSelect && !autoSelectedRef.current && !activeConvRef.current && list.length > 0) {
        autoSelectedRef.current = true;
        activeConvRef.current = list[0].conversation_id;
        setActiveConversation(list[0].conversation_id);
      }
    } catch (err) {
      if (!mountedRef.current) return;
      setConversations([]);
      setConvListError(errorText(err));
    }
  }, []);

  const loadConversation = useCallback(async (conversationId: string) => {
    const token = ++loadTokenRef.current;
    if (!conversationId) {
      setServerMessages([]);
      setConvLoading(false);
      setConvError(null);
      return;
    }
    setConvLoading(true);
    setConvError(null);
    try {
      const result = await api.getChat(conversationId);
      if (!mountedRef.current || token !== loadTokenRef.current) return;
      const messages = Array.isArray(result.messages) ? result.messages : [];
      setServerMessages(messages);
    } catch (err) {
      if (!mountedRef.current || token !== loadTokenRef.current) return;
      setConvError(errorText(err));
      setServerMessages([]);
    } finally {
      if (mountedRef.current && token === loadTokenRef.current) setConvLoading(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void refreshConversations(true);
    return () => {
      mountedRef.current = false;
      chatSeqRef.current += 1;
      deepSeqRef.current += 1;
    };
  }, [refreshConversations]);

  useEffect(() => {
    void loadConversation(activeConversation);
  }, [activeConversation, loadConversation]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 200) + "px";
  }, [draft]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [serverMessages, extras, convLoading]);

  const updateSystem = useCallback(
    (id: string, patch: { text?: string; tone?: "info" | "success" | "error" }) => {
      if (!mountedRef.current) return;
      setExtras((prev) =>
        prev.map((extra) =>
          extra.kind === "system" && extra.id === id ? { ...extra, ...patch } : extra,
        ),
      );
    },
    [],
  );

  const appendJobMessages = useCallback(async (jobId: string) => {
    try {
      const result = await api.jobMessages(jobId);
      if (!mountedRef.current) return;
      const messages = Array.isArray(result.messages) ? result.messages : [];
      const texts = messages
        .filter((message) => typeof message.text === "string" && message.text.trim() !== "")
        .map((message) => ({ role: message.role, text: message.text }));
      if (texts.length === 0) {
        setExtras((prev) => [...prev, systemExtra("任务已完成，但没有返回文本结果。", "info", true)]);
        return;
      }
      setExtras((prev) => [
        ...prev,
        ...texts.map((message) =>
          message.role === "user" ? systemExtra(message.text, "info", true) : assistantExtra(message.text),
        ),
      ]);
    } catch (err) {
      if (!mountedRef.current) return;
      setExtras((prev) => [...prev, systemExtra("深度任务结果读取失败：" + errorText(err), "error", true)]);
    }
  }, []);

  const pollDeep = useCallback(
    async (jobId: string, systemId: string, seq: number) => {
      const deadline = Date.now() + 20 * 60 * 1000;
      while (mountedRef.current && deepSeqRef.current === seq) {
        if (Date.now() > deadline) {
          updateSystem(systemId, {
            tone: "error",
            text: `深度任务仍在运行，已停止跟踪（${jobId}），可在「运行详情」里继续查看。`,
          });
          return;
        }
        await sleep(2000);
        if (!mountedRef.current || deepSeqRef.current !== seq) return;
        try {
          const job = await api.getJob(jobId);
          if (!mountedRef.current || deepSeqRef.current !== seq) return;
          const status = String(job.status || "");
          if (!TERMINAL_JOB_STATUSES.has(status)) {
            updateSystem(systemId, { tone: "info", text: `深度任务${jobLabel(status)}（${jobId}）…` });
            continue;
          }
          if (status === "completed") {
            updateSystem(systemId, { tone: "success", text: `深度任务已完成（${jobId}）` });
            await appendJobMessages(jobId);
            return;
          }
          const detail = typeof job.error === "string" && job.error ? job.error : "没有返回错误详情";
          updateSystem(systemId, { tone: "error", text: `深度任务${jobLabel(status)}：${detail}` });
          return;
        } catch (err) {
          updateSystem(systemId, { text: `深度任务状态读取失败，继续重试…（${errorText(err)}）` });
        }
      }
    },
    [appendJobMessages, updateSystem],
  );

  const startDeep = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      if (!csrf) {
        setExtras((prev) => [
          ...prev,
          systemExtra("会话未就绪（缺少 CSRF 令牌），请刷新页面后再试。", "error", false),
        ]);
        return;
      }
      const systemId = nextLocalId();
      setDraft("");
      setSending(true);
      setExtras((prev) => [
        ...prev,
        { id: nextLocalId(), kind: "user", text: trimmed, ts: Date.now(), sticky: true },
        { id: systemId, kind: "system", text: "已提交深度任务，正在排队…", ts: Date.now(), tone: "info", sticky: true },
      ]);
      let jobId = "";
      try {
        const result = await api.submit(
          {
            mode: "self_improvement",
            message: trimmed,
            request_id: "chat-" + makeRequestId(),
            execution_constraints: {},
          },
          csrf,
        );
        jobId = result.job_id || "";
        if (!jobId) throw new Error(result.error || "后端没有返回 job_id");
      } catch (err) {
        if (!mountedRef.current) return;
        setSending(false);
        updateSystem(systemId, { tone: "error", text: "深度任务提交失败：" + errorText(err) });
        return;
      }
      if (!mountedRef.current) return;
      setSending(false);
      updateSystem(systemId, { tone: "info", text: `深度任务已创建（${jobId}），正在研究…` });
      const seq = ++deepSeqRef.current;
      void pollDeep(jobId, systemId, seq);
    },
    [csrf, pollDeep, sending, updateSystem],
  );

  type PollOutcome = { kind: "done" | "cancelled" } | { kind: "failed"; message: string };

  const finishPolling = useCallback(
    async (conversation: string, seq: number): Promise<PollOutcome> => {
      const deadline = Date.now() + 120_000;
      let lastError = "";
      while (mountedRef.current && chatSeqRef.current === seq) {
        if (Date.now() > deadline) {
          return { kind: "failed", message: lastError ? "等待回复超时（" + lastError + "）" : "等待回复超时，未收到助手消息。" };
        }
        await sleep(1000);
        if (!mountedRef.current || chatSeqRef.current !== seq) break;
        try {
          const result = await api.getChat(conversation);
          if (!mountedRef.current || chatSeqRef.current !== seq) break;
          const messages = Array.isArray(result.messages) ? result.messages : [];
          // Contract: an assistant message is terminal when status is "done"
          // (success) or "error" (LLM failure; text carries the explanation).
          const assistant = messages.filter((message) => message.role === "assistant");
          const errored = assistant.find(
            (message) => String(message.status || "") === "error",
          );
          if (errored) {
            loadTokenRef.current += 1;
            chatSeqRef.current += 1;
            setServerMessages(messages);
            setSending(false);
            setExtras((prev) => [
              ...prev.filter((extra) => extra.sticky === true),
              systemExtra(
                "回复失败：" + (errored.text || "模型调用失败"),
                "error",
                false,
                { mode: "poll", text: "", conversation },
              ),
            ]);
            return { kind: "done" };
          }
          const answered = assistant.some(
            (message) =>
              String(message.status || "") === "done" ||
              (message.text.trim() !== "" && !PENDING_STATUSES.has(String(message.status || ""))),
          );
          if (answered) {
            loadTokenRef.current += 1;
            chatSeqRef.current += 1;
            setServerMessages(messages);
            setSending(false);
            // Server thread now has the user + assistant turns; only keep
            // deep-task bubbles that have no server counterpart.
            setExtras((prev) => prev.filter((extra) => extra.sticky === true));
            void refreshConversations(false);
            return { kind: "done" };
          }
        } catch (err) {
          lastError = errorText(err);
          // A missing route / conversation will never resolve by waiting.
          if (lastError.startsWith("HTTP 404")) {
            return { kind: "failed", message: "会话接口不可用（" + lastError + "）" };
          }
        }
      }
      return { kind: "cancelled" };
    },
    [refreshConversations],
  );

  const startChat = useCallback(
    async (text: string, submitRetry: boolean) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      if (!csrf) {
        setExtras((prev) => [
          ...prev,
          systemExtra("会话未就绪（缺少 CSRF 令牌），请刷新页面后再试。", "error", false),
        ]);
        return;
      }
      const conversation = activeConvRef.current;
      const seq = ++chatSeqRef.current;
      setDraft("");
      setSending(true);
      setExtras((prev) => {
        const next = prev.filter((extra) => extra.kind !== "thinking");
        const withUser: Extra[] = submitRetry
          ? next
          : [...next, { id: nextLocalId(), kind: "user", text: trimmed, ts: Date.now() }];
        return [...withUser, thinkingExtra("思考中…")];
      });
      textareaRef.current?.focus();
      try {
        const result = await api.sendChat({ message: trimmed, conversation_id: conversation }, csrf);
        if (!mountedRef.current) return;
        const resolved = result.conversation_id || conversation;
        if (resolved && resolved !== activeConvRef.current) {
          activeConvRef.current = resolved;
          autoSelectedRef.current = true;
          setActiveConversation(resolved);
        }
        const outcome = await finishPolling(resolved, seq);
        if (!mountedRef.current) return;
        if (outcome.kind === "cancelled") {
          setSending(false);
          return;
        }
        if (outcome.kind === "failed") {
          setSending(false);
          setExtras((prev) => [
            ...prev.filter((extra) => extra.kind !== "thinking"),
            systemExtra("回复失败：" + outcome.message, "error", false, {
              mode: "poll",
              text: trimmed,
              conversation: resolved,
            }),
          ]);
        }
      } catch (err) {
        if (!mountedRef.current) return;
        setSending(false);
        setExtras((prev) => [
          ...prev.filter((extra) => extra.kind !== "thinking"),
          systemExtra("发送失败：" + errorText(err), "error", false, {
            mode: "submit",
            text: trimmed,
            conversation,
          }),
        ]);
      }
    },
    [csrf, finishPolling, sending],
  );

  const retryExtra = useCallback(
    async (extra: Extra) => {
      if (extra.kind !== "system" || !extra.retry || sending) return;
      const retry = extra.retry;
      setExtras((prev) => prev.filter((item) => item.id !== extra.id));
      if (retry.mode === "submit") {
        await startChat(retry.text, true);
        return;
      }
      const conversation = retry.conversation || activeConvRef.current;
      if (!conversation) {
        setExtras((prev) => [
          ...prev,
          systemExtra("没有可轮询的会话，请重新发送消息。", "error", false),
        ]);
        return;
      }
      const seq = ++chatSeqRef.current;
      setSending(true);
      setExtras((prev) => [...prev, thinkingExtra("仍在等待助手回复…")]);
      const outcome = await finishPolling(conversation, seq);
      if (!mountedRef.current) return;
      if (outcome.kind === "cancelled") {
        setSending(false);
        return;
      }
      if (outcome.kind === "failed") {
        setSending(false);
        setExtras((prev) => [
          ...prev.filter((item) => item.kind !== "thinking"),
          systemExtra("回复失败：" + outcome.message, "error", false, {
            mode: "poll",
            text: retry.text,
            conversation,
          }),
        ]);
      }
    },
    [finishPolling, sending, startChat],
  );

  const selectConversation = useCallback((conversationId: string) => {
    if (conversationId === activeConvRef.current) return;
    chatSeqRef.current += 1;
    activeConvRef.current = conversationId;
    autoSelectedRef.current = true;
    setActiveConversation(conversationId);
    setExtras([]);
    setConvError(null);
    setServerMessages([]);
  }, []);

  const newConversation = useCallback(() => {
    chatSeqRef.current += 1;
    activeConvRef.current = "";
    autoSelectedRef.current = true;
    setActiveConversation("");
    setServerMessages([]);
    setExtras([]);
    setConvError(null);
    setDraft("");
    textareaRef.current?.focus();
  }, []);

  const handleSend = useCallback(() => {
    const text = draft.trim();
    if (!text || sending) return;
    if (deepMode) void startDeep(text);
    else void startChat(text, false);
  }, [deepMode, draft, sending, startChat, startDeep]);

  const showEmpty =
    serverMessages.length === 0 && extras.length === 0 && !convLoading && !convError;

  return (
    <section className="chat-shell">
      <aside className="chat-sidebar panel">
        <div className="chat-sidebar-head">
          <div className="chat-sidebar-title">
            <span className="eyebrow">CONVERSATIONS</span>
            <h2>会话</h2>
          </div>
          <button className="ghost chat-new" onClick={newConversation}>+ 新建会话</button>
        </div>
        {convListError && (
          <div className="chat-sidebar-error">
            <p>会话列表读取失败：{convListError}</p>
            <button className="ghost" onClick={() => void refreshConversations(false)}>重试</button>
          </div>
        )}
        <div className="conv-list">
          {conversations === null && !convListError && <p className="muted">正在读取会话…</p>}
          {conversations !== null && conversations.length === 0 && !convListError && (
            <p className="muted">还没有会话。发一条消息，这里就会出现新的对话。</p>
          )}
          {(conversations || []).map((conversation) => {
            const title = (conversation.title || "").trim() || "未命名会话";
            const updated = parseTs(conversation.updated_at);
            return (
              <button
                key={conversation.conversation_id}
                className={
                  "conv-item" + (conversation.conversation_id === activeConversation ? " active" : "")
                }
                onClick={() => selectConversation(conversation.conversation_id)}
              >
                <span className="conv-item-head">
                  <strong>{title}</strong>
                  <time>{fmtRelative(updated)}</time>
                </span>
                <span className="conv-item-last">{conversation.last_message || "…"}</span>
              </button>
            );
          })}
        </div>
      </aside>

      <section className="chat-main panel">
        <div className="chat-scroll" ref={scrollRef}>
          {activeConversation && convLoading && serverMessages.length === 0 && (
            <p className="chat-hint">正在读取消息…</p>
          )}
          {convError && (
            <div className="chat-error">
              <p>会话读取失败：{convError}</p>
              <button className="ghost" onClick={() => void loadConversation(activeConvRef.current)}>重试</button>
            </div>
          )}
          {serverMessages.map((message, index) => (
            <ServerBubble key={"server-" + index} message={message} />
          ))}
          {extras.map((extra) => (
            <ExtraBubble key={extra.id} extra={extra} onRetry={(item) => void retryExtra(item)} />
          ))}
          {showEmpty && (
            <div className="chat-empty">
              <div className="chat-empty-mark">P</div>
              <h2>问点什么，或打开深度任务让它自己研究</h2>
              <p>
                直接输入问题，回车发送；打开下方「深度任务」后，Partner 会把它当成一份研究任务自己跑完，
                再把结果带回来。
              </p>
              <div className="chat-empty-tips">
                <span>Enter 发送 · Shift+Enter 换行</span>
                <span>会话自动保存在左侧</span>
              </div>
            </div>
          )}
        </div>

        <div className={"chat-composer" + (deepMode ? " deep-on" : "")}>
          <textarea
            ref={textareaRef}
            value={draft}
            rows={2}
            placeholder={
              deepMode
                ? "描述你想让它自己研究的目标…（Enter 启动深度任务，Shift+Enter 换行）"
                : "问点什么…（Enter 发送，Shift+Enter 换行）"
            }
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                handleSend();
              }
            }}
          />
          <div className="chat-composer-bar">
            <button
              type="button"
              className={"deep-toggle" + (deepMode ? " active" : "")}
              aria-pressed={deepMode}
              title="打开后发送走 /api/submit，创建深度研究 Job"
              onClick={() => setDeepMode((value) => !value)}
            >
              <span className="deep-dot" />
              深度任务
            </button>
            <span className="chat-composer-hint">
              {deepMode
                ? "发送后由后端研究任务接管，每 2 秒轮询进度"
                : sending
                  ? "正在等待回复…"
                  : "Enter 发送 · Shift+Enter 换行"}
            </span>
            <button
              className="primary chat-send"
              disabled={sending || draft.trim() === ""}
              onClick={handleSend}
            >
              {sending ? "发送中…" : deepMode ? "启动深度任务" : "发送"}
            </button>
          </div>
        </div>
      </section>
    </section>
  );
}
