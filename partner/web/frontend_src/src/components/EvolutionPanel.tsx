// Evolution console: current status + one request input + one merged history.
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { EvolutionSnapshot } from "../lib/api";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function fmtWhen(value?: string | null): string {
  if (!value) return "时间未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "时间未知";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function EvolutionPanel({
  open,
  onClose,
  csrf,
}: {
  open: boolean;
  onClose: () => void;
  csrf: string;
}) {
  const [snapshot, setSnapshot] = useState<EvolutionSnapshot | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState("");
  const [instruction, setInstruction] = useState("");
  const [notice, setNotice] = useState("");
  const streamRef = useRef<EventSource | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setSnapshot(await api.evolution());
    } catch (err) {
      setError(errText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    if (typeof EventSource !== "undefined") {
      try {
        const stream = new EventSource("/api/evolution/events/stream");
        stream.onmessage = () => void load();
        stream.onerror = () => stream.close();
        streamRef.current = stream;
      } catch {
        streamRef.current = null;
      }
    }
    return () => {
      window.clearInterval(timer);
      streamRef.current?.close();
      streamRef.current = null;
    };
  }, [open, load]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const send = useCallback(async () => {
    const text = instruction.trim();
    if (!text) return;
    setBusy("instruct");
    setNotice("");
    setInstruction("");
    try {
      const result = await api.evolutionAction("instruct", { text }, csrf);
      if (result.started) setNotice("已开始自进化。");
      else if (result.queued) {
        const position = Number(result.position || 0);
        setNotice(position > 0 ? `已排队，前面还有 ${position} 个任务。` : "已排队。");
      } else if (result.error) setNotice(`没有成功：${result.error}`);
      await load();
    } catch (err) {
      setNotice(`没有成功：${errText(err)}`);
    } finally {
      setBusy("");
    }
  }, [csrf, instruction, load]);

  if (!open) return null;
  const view = snapshot?.self_evolution;
  const current = view?.current || null;
  const queue = view?.queue;
  const pending = queue?.pending || [];
  const history = view?.history || [];
  const running = view?.status === "running" || !!current;

  return (
    <div
      className="system-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="system-panel evolution-panel" role="dialog" aria-modal="true" aria-label="自进化">
        <header className="system-panel-head">
          <div className="system-panel-title">
            <h2>自进化</h2>
            <p>用户请求与系统自动发现的任务都进入同一个单进程队列。</p>
          </div>
          <div className="system-head-actions">
            <button type="button" className="ghost" disabled={loading} onClick={() => void load()}>
              {loading ? "刷新中…" : "刷新"}
            </button>
            <button type="button" className="system-close" aria-label="关闭自进化" onClick={onClose}>
              ×
            </button>
          </div>
        </header>

        <div className="system-panel-body">
          {error ? (
            <div className="system-error">
              <span>自进化记录读取失败：{error}</span>
              <button type="button" className="ghost" onClick={() => void load()}>
                重试
              </button>
            </div>
          ) : null}

          {!snapshot && loading ? <p className="system-muted">正在读取自进化记录…</p> : null}

          {snapshot ? (
            <>
              <section className={"evo-now" + (running ? " is-running" : "")}>
                <div className="evo-now-head">
                  <span className={"evo-dot" + (running ? " busy" : "")} />
                  <div>
                    <h3>{running ? "正在自进化" : "当前空闲"}</h3>
                    <p>{running
                      ? current?.summary || "系统正在执行一个自进化任务。"
                      : pending.length
                        ? `队列里有 ${pending.length} 个任务，等待启动。`
                        : "没有正在运行的任务。输入要求后会立即开始。"}</p>
                  </div>
                </div>
                <div className="evo-instruct">
                  <input
                    aria-label="给自进化的要求"
                    value={instruction}
                    onChange={(event) => setInstruction(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" && !event.shiftKey) void send();
                    }}
                    placeholder="用自然语言告诉它要改什么"
                  />
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busy !== "" || !instruction.trim()}
                    onClick={() => void send()}
                  >
                    发送
                  </button>
                </div>
                {notice ? <p className="system-muted evo-notice">{notice}</p> : null}
                {pending.length ? (
                  <div className="evo-queue">
                    <div className="system-section-head">
                      <h3>排队中</h3>
                      <span className="system-section-note">{pending.length} 个</span>
                    </div>
                    <ol>
                      {pending.map((row, index) => (
                        <li key={row.id || `${row.at}-${index}`}>
                          <span className="evo-queue-position">{index + 1}</span>
                          <span>{row.text}</span>
                        </li>
                      ))}
                    </ol>
                  </div>
                ) : null}
              </section>

              <section className="system-section" aria-label="自进化历史记录">
                <div className="system-section-head">
                  <h3>历史记录</h3>
                  <span className="system-section-note">请求与运行结果</span>
                </div>
                {history.length === 0 ? (
                  <p className="system-muted">还没有记录。</p>
                ) : (
                  <ul className="evo-history">
                    {history.slice(0, 20).map((row, index) => (
                      <li className="evo-history-row" key={`${row.when}-${index}`}>
                        <div className="evo-history-head">
                          <span className={"evo-source " + row.source}>{row.source_label}</span>
                          <span className="evo-record-time">{fmtWhen(row.when)}</span>
                          <span className={"evo-outcome " + (row.outcome === "已完成" ? "done" : row.outcome === "正在自进化" ? "running" : "failed")}>
                            {row.outcome}
                          </span>
                          {row.production_effective ? <span className="evo-prod">已落地</span> : null}
                        </div>
                        <p className="evo-history-request">{row.request}</p>
                        <p className="evo-history-result">{row.summary}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
