import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import type { ChatMessage, ConversationSummary, Job, JobTimeline } from "../lib/api";
import { View } from "../lib/views";
import { currentStepLabel, jobStatusLabel } from "../lib/labels";
import { TimelineList } from "../components/TimelineList";

type Retry = { mode: "submit" | "poll"; text: string; conversation: string };

type WorkCard = {
  id: string;
  kind: "work";
  ts: number;
  jobId: string;
  status: string;
  /** Raw current_event_id; mapped to Chinese at render time. */
  step: string;
  error: string;
  /** Original message, kept for the no-candidate-opportunity fallback. */
  request: string;
  fallbackState: "" | "running" | "done";
  sticky: boolean;
};

type Extra =
  | { id: string; kind: "user"; text: string; ts: number; sticky?: boolean }
  | { id: string; kind: "assistant"; text: string; ts: number; note?: string; sticky?: boolean }
  | { id: string; kind: "thinking"; text: string; ts: number; sticky?: boolean }
  | {
      id: string;
      kind: "system";
      text: string;
      ts: number;
      tone: "info" | "success" | "error";
      sticky?: boolean;
      retry?: Retry;
    }
  | WorkCard;

type SendMode = "chat" | "work";

const PENDING_STATUSES = new Set(["thinking", "pending", "queued", "running", "dispatched", "assigned"]);
const TERMINAL_JOB_STATUSES = new Set(["completed", "failed", "cancelled"]);

const FALLBACK_NOTE = "这次工作流程没找到可执行事项，已改用对话回答";
const WORK_FALLBACK_MARKER = "no candidate opportunity";

const EMPTY_EXAMPLES: Array<{ title: string; question: string; mode: SendMode }> = [
  {
    title: "了解 Partner",
    question: "用一句话介绍你自己，并说明你现在能帮我做什么。",
    mode: "chat",
  },
  {
    title: "梳理最近的进展",
    question: "帮我总结一下最近的运行记录里，有哪些值得关注的结论。",
    mode: "chat",
  },
  {
    title: "发起一个工作",
    question: "帮我研究一个可以提升模型效果的自进化方案，并给出可验证的步骤。",
    mode: "work",
  },
];

/* ------------------------------------------------------------------ icons */
function BrandMark({ size = 34 }: { size?: number }) {
  return (
    <span className="brand-mark" style={{ width: size, height: size }}>
      P
    </span>
  );
}

function MenuIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M2 4h12M2 8h12M2 12h12" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
      <path d="M7 2.5v9M2.5 7h9" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function SendIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 13V3.6M4.1 7.3 8 3.4l3.9 3.9" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
      <rect x="1.2" y="1.2" width="6.4" height="6.4" rx="1.4" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <path d="M4.4 4.4h5c.7 0 1.4.7 1.4 1.4v5" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
      <path d="m2.2 6.2 2.5 2.6 5.1-5.4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/* --------------------------------------------------------------- helpers */
let localIdSeed = 0;
function nextLocalId(): string {
  localIdSeed += 1;
  return "local-" + localIdSeed;
}

// crypto.randomUUID only exists in secure contexts; the console is often
// reached over plain http, so fall back to a timestamp seed.
function makeRequestId(): string {
  const cryptoObj = typeof crypto !== "undefined" ? crypto : undefined;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") return cryptoObj.randomUUID();
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
}

function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

function parseTs(value: string | number | null | undefined): number {
  if (typeof value === "number" && Number.isFinite(value)) return value > 1e12 ? value : value * 1000;
  if (typeof value === "string" && value.trim()) {
    const numeric = Number(value);
    if (Number.isFinite(numeric) && numeric > 0) return numeric > 1e12 ? numeric : numeric * 1000;
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) return parsed;
  }
  return 0;
}

function fmtClock(ts: number): string {
  if (!ts) return "";
  const date = new Date(ts);
  const now = new Date();
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  return date.toDateString() === now.toDateString()
    ? `${hh}:${mm}`
    : `${date.getMonth() + 1}/${date.getDate()} ${hh}:${mm}`;
}

function fmtRelative(ts: number): string {
  if (!ts) return "";
  const diff = Date.now() - ts;
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  return fmtClock(ts);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.setAttribute("readonly", "true");
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

function assistantExtra(text: string, sticky = false, note?: string): Extra {
  return { id: nextLocalId(), kind: "assistant", text, ts: Date.now(), note, sticky };
}

function thinkingExtra(text: string): Extra {
  return { id: nextLocalId(), kind: "thinking", text, ts: Date.now() };
}

function systemExtra(
  text: string,
  tone: "info" | "success" | "error",
  sticky = false,
  retry?: Retry,
): Extra {
  return { id: nextLocalId(), kind: "system", text, ts: Date.now(), tone, sticky, retry };
}

/* ----------------------------------------------------------- sub views */
function ThinkingRow({ text }: { text: string }) {
  return (
    <div className="msg-row assistant">
      <span className="msg-avatar">P</span>
      <div className="msg-stack">
        <div className="bubble bubble-assistant bubble-thinking">
          <span className="thinking-dots">
            <i />
            <i />
            <i />
          </span>
          {text}
        </div>
      </div>
    </div>
  );
}

function CopyAction({ copied, onCopy }: { copied: boolean; onCopy: () => void }) {
  return (
    <button type="button" className={"action-btn" + (copied ? " done" : "")} onClick={onCopy}>
      {copied ? <CheckIcon /> : <CopyIcon />}
      {copied ? "已复制" : "复制"}
    </button>
  );
}

function WorkRow({
  card,
  open,
  timeline,
  loading,
  error,
  onToggle,
}: {
  card: WorkCard;
  open: boolean;
  timeline?: JobTimeline;
  loading?: boolean;
  error?: string;
  onToggle: () => void;
}) {
  const failed = card.status === "failed" || card.status === "cancelled";
  const step = currentStepLabel(card.step);
  return (
    <div className="msg-row assistant">
      <span className="msg-avatar work-avatar">W</span>
      <div className="msg-stack">
        <div className={"work-card" + (failed ? " failed" : "")}>
          <div className="work-card-head">
            <span className="work-tag">工作</span>
            {card.jobId ? (
              <code className="work-job-id" title={card.jobId}>
                {card.jobId}
              </code>
            ) : (
              <span className="muted">正在提交…</span>
            )}
            <span className={"status-badge status-" + (card.status || "pending")}>
              {jobStatusLabel(card.status)}
            </span>
          </div>
          <div className="work-card-body">
            {card.status !== "failed" && card.status !== "cancelled" ? (
              <p>
                {step ? (
                  <>
                    当前步骤：{step}
                    <code className="work-step-raw">{card.step}</code>
                  </>
                ) : (
                  <>
                    {card.status === "queued"
                      ? "排队中，每 2 秒同步一次进度…"
                      : card.status === "completed"
                        ? "工作已完成。"
                        : "正在运行，每 2 秒同步一次进度…"}
                  </>
                )}
              </p>
            ) : null}
            {card.error ? <p className="work-error">{card.error}</p> : null}
            {card.fallbackState === "running" ? <p className="muted">正在改用对话回答…</p> : null}
            {card.fallbackState === "done" ? (
              <p className="muted">这次工作没有可执行事项，下面是用对话给出的回答。</p>
            ) : null}
            {card.jobId ? (
              <button type="button" className="link-btn" onClick={onToggle}>
                {open ? "收起运行记录" : "查看运行记录"}
              </button>
            ) : null}
          </div>
          {open && card.jobId ? (
            <div className="work-steps">
              {loading ? (
                <p className="muted">正在读取步骤…</p>
              ) : error ? (
                <p className="work-error">步骤读取失败：{error}</p>
              ) : (
                <TimelineList events={timeline?.history || timeline?.events || []} />
              )}
            </div>
          ) : null}
        </div>
        <div className="msg-meta">
          <span className="msg-time">{fmtClock(card.ts)}</span>
        </div>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- page */
export function Chat({ csrf, onNavigate }: { csrf?: string; onNavigate?: (view: View) => void }) {
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null);
  const [convListError, setConvListError] = useState<string | null>(null);
  const [activeConversation, setActiveConversation] = useState("");
  const [serverMessages, setServerMessages] = useState<ChatMessage[]>([]);
  const [extras, setExtras] = useState<Extra[]>([]);
  const [convLoading, setConvLoading] = useState(false);
  const [convError, setConvError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [mode, setMode] = useState<SendMode>("chat");
  const [sending, setSending] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [online, setOnline] = useState<boolean | null>(null);
  const [model, setModel] = useState("");
  const [copiedKey, setCopiedKey] = useState("");
  const [openSteps, setOpenSteps] = useState<Record<string, boolean>>({});
  const [timelines, setTimelines] = useState<Record<string, JobTimeline>>({});
  const [timelineLoading, setTimelineLoading] = useState<Record<string, boolean>>({});
  const [timelineError, setTimelineError] = useState<Record<string, string>>({});

  const mountedRef = useRef(true);
  const activeConvRef = useRef("");
  const chatSeqRef = useRef(0);
  const workSeqRef = useRef(0);
  const loadTokenRef = useRef(0);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const refreshConversations = useCallback(async () => {
    try {
      const result = await api.listConversations();
      if (!mountedRef.current) return;
      setConversations(Array.isArray(result.conversations) ? result.conversations : []);
      setConvListError(null);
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
      setServerMessages(Array.isArray(result.messages) ? result.messages : []);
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
    void refreshConversations();
    let cancelled = false;
    api
      .healthz()
      .then(() => !cancelled && mountedRef.current && setOnline(true))
      .catch(() => !cancelled && mountedRef.current && setOnline(false));
    api
      .config()
      .then((cfg) => !cancelled && mountedRef.current && setModel(cfg.model || ""))
      .catch(() => undefined);
    return () => {
      cancelled = true;
      mountedRef.current = false;
      chatSeqRef.current += 1;
      workSeqRef.current += 1;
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

  const handleCopy = useCallback(async (key: string, text: string) => {
    const ok = await copyText(text);
    if (!ok || !mountedRef.current) return;
    setCopiedKey(key);
    window.setTimeout(() => {
      if (mountedRef.current) setCopiedKey((value) => (value === key ? "" : value));
    }, 1600);
  }, []);

  const patchWork = useCallback(
    (id: string, patch: Partial<Omit<WorkCard, "id" | "kind">>) => {
      if (!mountedRef.current) return;
      setExtras((prev) =>
        prev.map((extra) => (extra.kind === "work" && extra.id === id ? { ...extra, ...patch } : extra)),
      );
    },
    [],
  );

  const toggleWorkSteps = useCallback(
    (jobId: string) => {
      setOpenSteps((prev) => ({ ...prev, [jobId]: !prev[jobId] }));
      if (!timelines[jobId]) {
        setTimelineLoading((prev) => ({ ...prev, [jobId]: true }));
        void api
          .jobTimeline(jobId)
          .then((result) => {
            if (!mountedRef.current) return;
            setTimelines((prev) => ({ ...prev, [jobId]: result }));
            setTimelineError((prev) => ({ ...prev, [jobId]: "" }));
          })
          .catch((err) => {
            if (!mountedRef.current) return;
            setTimelineError((prev) => ({ ...prev, [jobId]: errorText(err) }));
          })
          .finally(() => {
            if (mountedRef.current) setTimelineLoading((prev) => ({ ...prev, [jobId]: false }));
          });
      }
    },
    [timelines],
  );

  const appendJobMessages = useCallback(async (jobId: string) => {
    try {
      const result = await api.jobMessages(jobId);
      if (!mountedRef.current) return;
      const messages = Array.isArray(result.messages) ? result.messages : [];
      const answers = messages
        .filter((item) => item.role !== "user" && typeof item.text === "string" && item.text.trim() !== "")
        .map((item) => item.text.trim());
      if (answers.length === 0) {
        setExtras((prev) => [...prev, systemExtra("工作已完成，但没有返回文本结果。", "info", true)]);
        return;
      }
      setExtras((prev) => [...prev, ...answers.map((text) => assistantExtra(text, true))]);
    } catch (err) {
      if (!mountedRef.current) return;
      setExtras((prev) => [
        ...prev,
        systemExtra("工作结果读取失败：" + errorText(err), "error", true),
      ]);
    }
  }, []);

  // Fallback: the work flow found no actionable item, so ask the same
  // message through /api/chat and surface the answer with a small prefix.
  const runFallback = useCallback(
    async (cardId: string, text: string, seq: number) => {
      if (!csrf || !mountedRef.current) return;
      patchWork(cardId, { fallbackState: "running" });
      try {
        const result = await api.sendChat(
          { message: text, conversation_id: activeConvRef.current },
          csrf,
        );
        const conversation = result.conversation_id || activeConvRef.current;
        if (conversation && conversation !== activeConvRef.current) {
          activeConvRef.current = conversation;
          setActiveConversation(conversation);
        }
        const deadline = Date.now() + 120_000;
        let lastError = "";
        while (mountedRef.current && workSeqRef.current === seq) {
          if (Date.now() > deadline) {
            throw new Error(lastError ? "等待回答超时（" + lastError + "）" : "等待回答超时");
          }
          await sleep(1200);
          if (!mountedRef.current || workSeqRef.current !== seq) return;
          try {
            const res = await api.getChat(conversation);
            if (!mountedRef.current || workSeqRef.current !== seq) return;
            const assistantMessages = (res.messages || []).filter((item) => item.role === "assistant");
            const errored = assistantMessages.find((item) => String(item.status || "") === "error");
            if (errored) throw new Error(errored.text || "模型调用失败");
            const answered = [...assistantMessages]
              .reverse()
              .find(
                (item) =>
                  String(item.status || "") === "done" ||
                  (item.text.trim() !== "" && !PENDING_STATUSES.has(String(item.status || ""))),
              );
            if (answered && answered.text.trim()) {
              setExtras((prev) => [...prev, assistantExtra(answered.text.trim(), true, FALLBACK_NOTE)]);
              patchWork(cardId, { fallbackState: "done" });
              void refreshConversations();
              return;
            }
          } catch (err) {
            lastError = errorText(err);
            if (lastError.startsWith("HTTP 404")) throw err;
          }
        }
      } catch (err) {
        if (!mountedRef.current) return;
        patchWork(cardId, {
          fallbackState: "",
          error: "改用对话回答也失败了：" + errorText(err),
        });
      }
    },
    [csrf, patchWork, refreshConversations],
  );

  const pollWork = useCallback(
    async (jobId: string, cardId: string, requestText: string, seq: number) => {
      const deadline = Date.now() + 30 * 60 * 1000;
      while (mountedRef.current && workSeqRef.current === seq) {
        await sleep(2000);
        if (!mountedRef.current || workSeqRef.current !== seq) return;
        if (Date.now() > deadline) {
          patchWork(cardId, { status: "failed", error: "跟踪超时，已停止同步进度。" });
          return;
        }
        let job: Job;
        try {
          job = await api.getJob(jobId);
        } catch {
          continue; // transient read failure: keep polling
        }
        if (!mountedRef.current || workSeqRef.current !== seq) return;
        const status = String(job.status || "");
        if (!TERMINAL_JOB_STATUSES.has(status)) {
          patchWork(cardId, {
            status: status || "running",
            step: String(job.current_event_id || ""),
          });
          continue;
        }
        if (status === "completed") {
          patchWork(cardId, { status: "completed", step: "" });
          await appendJobMessages(jobId);
          return;
        }
        const detail =
          typeof job.error === "string" && job.error.trim() ? job.error.trim() : "没有返回错误详情";
        patchWork(cardId, { status, step: "", error: detail });
        if (detail.includes(WORK_FALLBACK_MARKER)) {
          await runFallback(cardId, requestText, seq);
        }
        return;
      }
    },
    [appendJobMessages, patchWork, runFallback],
  );

  const startWork = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      if (!csrf) {
        setExtras((prev) => [
          ...prev,
          systemExtra("会话未就绪（缺少 CSRF 令牌），请刷新页面后再试。", "error"),
        ]);
        return;
      }
      const cardId = nextLocalId();
      setDraft("");
      setSending(true);
      setExtras((prev) => [
        ...prev,
        { id: nextLocalId(), kind: "user", text: trimmed, ts: Date.now(), sticky: true },
        {
          id: cardId,
          kind: "work",
          ts: Date.now(),
          jobId: "",
          status: "queued",
          step: "",
          error: "",
          request: trimmed,
          fallbackState: "",
          sticky: true,
        },
      ]);
      try {
        const result = await api.submit(
          {
            mode: "project_iteration",
            message: trimmed,
            request_id: "work-" + makeRequestId(),
            execution_constraints: {},
          },
          csrf,
        );
        const jobId = result.job_id || "";
        if (!jobId) throw new Error(result.error || "后端没有返回 job_id");
        if (!mountedRef.current) return;
        setSending(false);
        patchWork(cardId, { jobId, status: "queued" });
        const seq = ++workSeqRef.current;
        void pollWork(jobId, cardId, trimmed, seq);
      } catch (err) {
        if (!mountedRef.current) return;
        setSending(false);
        patchWork(cardId, { status: "failed", error: "工作提交失败：" + errorText(err) });
      }
    },
    [csrf, patchWork, pollWork, sending],
  );

  type PollOutcome = { kind: "done" | "cancelled" } | { kind: "failed"; message: string };

  const finishPolling = useCallback(
    async (conversation: string, seq: number): Promise<PollOutcome> => {
      const deadline = Date.now() + 120_000;
      let lastError = "";
      while (mountedRef.current && chatSeqRef.current === seq) {
        if (Date.now() > deadline) {
          return {
            kind: "failed",
            message: lastError ? "等待回复超时（" + lastError + "）" : "等待回复超时，未收到助手消息。",
          };
        }
        await sleep(1000);
        if (!mountedRef.current || chatSeqRef.current !== seq) break;
        try {
          const result = await api.getChat(conversation);
          if (!mountedRef.current || chatSeqRef.current !== seq) break;
          const messages = Array.isArray(result.messages) ? result.messages : [];
          const assistant = messages.filter((item) => item.role === "assistant");
          const errored = assistant.find((item) => String(item.status || "") === "error");
          if (errored) {
            loadTokenRef.current += 1;
            chatSeqRef.current += 1;
            setServerMessages(messages);
            setSending(false);
            setExtras((prev) => [
              ...prev.filter((extra) => extra.sticky === true),
              systemExtra("回复失败：" + (errored.text || "模型调用失败"), "error", false, {
                mode: "poll",
                text: "",
                conversation,
              }),
            ]);
            return { kind: "done" };
          }
          const answered = assistant.some(
            (item) =>
              String(item.status || "") === "done" ||
              (item.text.trim() !== "" && !PENDING_STATUSES.has(String(item.status || ""))),
          );
          if (answered) {
            loadTokenRef.current += 1;
            chatSeqRef.current += 1;
            setServerMessages(messages);
            setSending(false);
            setExtras((prev) => prev.filter((extra) => extra.sticky === true));
            void refreshConversations();
            return { kind: "done" };
          }
        } catch (err) {
          lastError = errorText(err);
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
    async (text: string, skipUserBubble: boolean) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      if (!csrf) {
        setExtras((prev) => [
          ...prev,
          systemExtra("会话未就绪（缺少 CSRF 令牌），请刷新页面后再试。", "error"),
        ]);
        return;
      }
      const conversation = activeConvRef.current;
      const seq = ++chatSeqRef.current;
      setDraft("");
      setSending(true);
      setExtras((prev) => {
        const next = prev.filter((extra) => extra.kind !== "thinking");
        const withUser: Extra[] = skipUserBubble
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
        setExtras((prev) => [...prev, systemExtra("没有可轮询的会话，请重新发送消息。", "error")]);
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

  const retryServerError = useCallback(
    (index: number) => {
      for (let i = index - 1; i >= 0; i -= 1) {
        const message = serverMessages[i];
        if (message.role === "user" && message.text.trim()) {
          void startChat(message.text, true);
          return;
        }
      }
      setExtras((prev) => [...prev, systemExtra("这条回复没有可重试的原始提问。", "error")]);
    },
    [serverMessages, startChat],
  );

  const selectConversation = useCallback((conversationId: string) => {
    setDrawerOpen(false);
    if (conversationId === activeConvRef.current) return;
    chatSeqRef.current += 1;
    workSeqRef.current += 1;
    activeConvRef.current = conversationId;
    setActiveConversation(conversationId);
    setExtras([]);
    setConvError(null);
    setServerMessages([]);
    setOpenSteps({});
    setTimelines({});
    setTimelineError({});
  }, []);

  const newConversation = useCallback(() => {
    setDrawerOpen(false);
    chatSeqRef.current += 1;
    workSeqRef.current += 1;
    activeConvRef.current = "";
    setActiveConversation("");
    setServerMessages([]);
    setExtras([]);
    setConvError(null);
    setDraft("");
    setOpenSteps({});
    setTimelines({});
    setTimelineError({});
    textareaRef.current?.focus();
  }, []);

  const sendText = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      if (mode === "work") void startWork(trimmed);
      else void startChat(trimmed, false);
    },
    [mode, sending, startChat, startWork],
  );

  const sendExample = useCallback(
    (example: { question: string; mode: SendMode }) => {
      if (sending) return;
      setMode(example.mode);
      if (example.mode === "work") void startWork(example.question);
      else void startChat(example.question, false);
    },
    [sending, startChat, startWork],
  );

  const currentTitle = useMemo(() => {
    const found = (conversations || []).find((item) => item.conversation_id === activeConversation);
    const title = (found?.title || "").trim();
    return title || (activeConversation ? "对话" : "新对话");
  }, [conversations, activeConversation]);

  const showEmpty =
    serverMessages.length === 0 && extras.length === 0 && !convLoading && !convError;

  const headerSub = sending
    ? "正在处理…"
    : mode === "work"
      ? "工作模式 · 提交后会建一个任务"
      : `${currentTitle === "新对话" ? "随时提问" : "对话"} · Enter 发送`;

  return (
    <div className="chat-app">
      <aside className={"chat-sidebar" + (drawerOpen ? " open" : "")}>
        <div className="sidebar-brand">
          <BrandMark />
          <div className="sidebar-brand-copy">
            <strong>Partner</strong>
            <small>研究工作台</small>
          </div>
        </div>

        <button type="button" className="btn-new" onClick={newConversation}>
          <PlusIcon />
          新建会话
        </button>

        <div className="conv-scroll">
          {convListError ? (
            <div className="conv-error">
              <p>会话列表读取失败：{convListError}</p>
              <button type="button" className="ghost" onClick={() => void refreshConversations()}>
                重试
              </button>
            </div>
          ) : conversations === null ? (
            <p className="conv-empty">正在读取会话…</p>
          ) : conversations.length === 0 ? (
            <p className="conv-empty">还没有会话，发一条消息就会出现在这里。</p>
          ) : (
            <>
              <span className="conv-group-label">最近会话</span>
              {conversations.map((conversation) => {
                const title = (conversation.title || "").trim() || "未命名会话";
                const updated = parseTs(conversation.updated_at);
                return (
                  <button
                    key={conversation.conversation_id}
                    type="button"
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
            </>
          )}
        </div>

        <div className="sidebar-foot">
          <span className={"status-dot" + (online === false ? " off" : "")} />
          <span>{online === false ? "服务不可用" : "服务在线"}</span>
          {model ? (
            <span className="model-chip" title={model}>
              {model}
            </span>
          ) : null}
        </div>
      </aside>

      {drawerOpen && (
        <button
          type="button"
          className="drawer-backdrop"
          aria-label="关闭会话列表"
          onClick={() => setDrawerOpen(false)}
        />
      )}

      <section className="chat-main">
        <header className="chat-header">
          <button type="button" className="menu-btn" aria-label="打开会话列表" onClick={() => setDrawerOpen(true)}>
            <MenuIcon />
          </button>
          <div className="header-title">
            <h1>{currentTitle}</h1>
            <small>{headerSub}</small>
          </div>
          <div className="header-actions">
            <button
              type="button"
              className="icon-text-btn manage-link"
              onClick={() => onNavigate?.("manage")}
            >
              管理
            </button>
          </div>
        </header>

        <div className="chat-thread" ref={scrollRef}>
          <div className="thread-inner">
            {activeConversation && convLoading && serverMessages.length === 0 && (
              <p className="thread-hint">正在读取消息…</p>
            )}
            {convError && (
              <div className="thread-error">
                <p>会话读取失败：{convError}</p>
                <button type="button" className="ghost" onClick={() => void loadConversation(activeConvRef.current)}>
                  重试
                </button>
              </div>
            )}

            {serverMessages.map((message, index) => {
              const role = message.role === "user" ? "user" : "assistant";
              const text = typeof message.text === "string" ? message.text : "";
              const status = typeof message.status === "string" ? message.status : "";
              const key = "server-" + index;
              if (role === "assistant" && !text.trim()) {
                if (status && PENDING_STATUSES.has(status)) return <ThinkingRow key={key} text="思考中…" />;
                return null;
              }
              if (!text.trim()) return null;
              const isError = status === "error";
              if (role === "user") {
                return (
                  <div className="msg-row user" key={key}>
                    <div className="msg-stack">
                      <div className="bubble bubble-user">{text}</div>
                      <div className="msg-meta">
                        <span className="msg-time">{fmtClock(parseTs(message.ts))}</span>
                      </div>
                    </div>
                  </div>
                );
              }
              return (
                <div className="msg-row assistant" key={key}>
                  <span className="msg-avatar">P</span>
                  <div className="msg-stack">
                    <div className={"bubble bubble-assistant" + (isError ? " is-error" : "")}>{text}</div>
                    <div className="msg-meta">
                      <span className="msg-time">{fmtClock(parseTs(message.ts))}</span>
                      <div className="msg-actions">
                        <CopyAction copied={copiedKey === key} onCopy={() => void handleCopy(key, text)} />
                        {isError && (
                          <button type="button" className="action-btn" onClick={() => retryServerError(index)}>
                            重试
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}

            {extras.map((extra) => {
              const key = extra.id;
              if (extra.kind === "user") {
                return (
                  <div className="msg-row user" key={key}>
                    <div className="msg-stack">
                      <div className="bubble bubble-user">{extra.text}</div>
                      <div className="msg-meta">
                        <span className="msg-time">{fmtClock(extra.ts)}</span>
                      </div>
                    </div>
                  </div>
                );
              }
              if (extra.kind === "thinking") {
                return <ThinkingRow key={key} text={extra.text} />;
              }
              if (extra.kind === "assistant") {
                return (
                  <div className="msg-row assistant" key={key}>
                    <span className="msg-avatar">P</span>
                    <div className="msg-stack">
                      <div className="bubble bubble-assistant">
                        {extra.note ? <div className="bubble-note">{extra.note}</div> : null}
                        {extra.text}
                      </div>
                      <div className="msg-meta">
                        <span className="msg-time">{fmtClock(extra.ts)}</span>
                        <div className="msg-actions">
                          <CopyAction copied={copiedKey === key} onCopy={() => void handleCopy(key, extra.text)} />
                        </div>
                      </div>
                    </div>
                  </div>
                );
              }
              if (extra.kind === "work") {
                return (
                  <WorkRow
                    key={key}
                    card={extra}
                    open={Boolean(extra.jobId && openSteps[extra.jobId])}
                    timeline={extra.jobId ? timelines[extra.jobId] : undefined}
                    loading={Boolean(extra.jobId && timelineLoading[extra.jobId])}
                    error={extra.jobId ? timelineError[extra.jobId] : undefined}
                    onToggle={() => extra.jobId && toggleWorkSteps(extra.jobId)}
                  />
                );
              }
              return (
                <div className={"system-note" + (extra.tone === "error" ? " error" : extra.tone === "success" ? " success" : "")} key={key}>
                  <span>{extra.text}</span>
                  {extra.retry && (
                    <button type="button" className="action-btn" onClick={() => void retryExtra(extra)}>
                      重试
                    </button>
                  )}
                </div>
              );
            })}

            {showEmpty && (
              <div className="chat-empty">
                <div className="chat-empty-mark">P</div>
                <h2>你好，我是 Partner</h2>
                <p>
                  发消息前先选「对话」或「工作」：对话直接回答，适合提问和确认；工作会建一个任务在后台跑完整流程，结果留在运行记录里。
                </p>
                <div className="chat-empty-hints">
                  <span>Enter 发送 · Shift+Enter 换行</span>
                  <span>会话自动保存在左侧</span>
                </div>
                <div className="example-grid">
                  {EMPTY_EXAMPLES.map((example) => (
                    <button
                      type="button"
                      className="example-card"
                      key={example.title}
                      onClick={() => sendExample(example)}
                    >
                      <strong>{example.title}</strong>
                      <span>{example.question}</span>
                      <em className="example-badge">{example.mode === "work" ? "工作" : "对话"}</em>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="chat-composer">
          <div className="chat-composer-inner">
            <div className="composer-modes">
              <div className="mode-switch" role="radiogroup" aria-label="发送方式">
                <button
                  type="button"
                  role="radio"
                  aria-checked={mode === "chat"}
                  className={"mode-option" + (mode === "chat" ? " active" : "")}
                  onClick={() => setMode("chat")}
                >
                  对话
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={mode === "work"}
                  className={"mode-option" + (mode === "work" ? " active" : "")}
                  onClick={() => setMode("work")}
                >
                  工作
                </button>
              </div>
              <span className="mode-tip">
                {mode === "work"
                  ? "工作：会建一个任务，跑几分钟，结果留在运行记录里"
                  : "对话：直接回答，适合提问和确认"}
              </span>
            </div>
            <div className={"chat-composer-box" + (mode === "work" ? " work" : "")}>
              <textarea
                ref={textareaRef}
                value={draft}
                rows={1}
                placeholder={
                  mode === "work"
                    ? "描述一个目标，我会建任务自己跑完…（Enter 提交工作）"
                    : "问点什么…（Enter 发送，Shift+Enter 换行）"
                }
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    sendText(draft);
                  }
                }}
              />
              <div className="chat-composer-bar">
                <span className="composer-hint">
                  {mode === "work" ? (
                    <>工作模式 · 提交后每 2 秒同步进度</>
                  ) : sending ? (
                    "正在等待回复…"
                  ) : (
                    "Enter 发送 · Shift+Enter 换行"
                  )}
                </span>
                <button
                  type="button"
                  className="send-btn"
                  aria-label={mode === "work" ? "提交工作" : "发送"}
                  disabled={sending || draft.trim() === ""}
                  onClick={() => sendText(draft)}
                >
                  <SendIcon />
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
