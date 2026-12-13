// Evolution console: a readable record of what the system noticed, tried and
// changed.  Technical daemon/cycle/candidate JSON is intentionally not shown.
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

  const act = useCallback(
    async (action: string, payload: Record<string, unknown> = {}) => {
      setBusy(action);
      setNotice("");
      try {
        const result = await api.evolutionAction(action, payload, csrf);
        const submitted = result.submitted === true;
        setNotice(submitted ? "已开始一次自进化，过程会记录在这里。" :
          action === "instruct" ? "要求已记录，正在开始自进化。" : "已执行。");
        await load();
      } catch (err) {
        setNotice(`没有成功：${errText(err)}`);
      } finally {
        setBusy("");
      }
    },
    [csrf, load],
  );

  if (!open) return null;
  const view = snapshot?.self_evolution;
  const current = view?.current || null;
  const last = view?.last || null;
  const records = view?.records || [];
  const instructionFeed = view?.instructions || [];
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
            <p>系统会自己发现问题、尝试修改，并留下可读的记录。</p>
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
                    <p>
                      {running
                        ? current?.summary || "系统正在尝试改进自己。"
                        : last
                          ? `上一次：${last.outcome}。${last.summary}`
                          : "还没有自进化记录。"}
                    </p>
                  </div>
                </div>
                <div className="evo-actions">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busy !== "" || running}
                    onClick={() => void act("run_now")}
                  >
                    {running ? "正在运行" : "开始自进化"}
                  </button>
                </div>
              </section>

              <section className="system-section" aria-label="自进化记录">
                <div className="system-section-head">
                  <h3>记录</h3>
                  <span className="system-section-note">系统做过什么、结果如何</span>
                </div>
                {records.length === 0 ? (
                  <p className="system-muted">还没有记录。</p>
                ) : (
                  <ul className="evo-record-list">
                    {records.slice(0, 6).map((row, index) => (
                      <li className="evo-record" key={`${row.when}-${index}`}>
                        <div className="evo-record-head">
                          <span className="evo-record-time">{fmtWhen(row.when)}</span>
                          <span className={"evo-outcome " + (row.outcome === "已完成" ? "done" : row.outcome === "正在自进化" ? "running" : "failed")}>
                            {row.outcome}
                          </span>
                        </div>
                        <p>{row.summary}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="system-section" aria-label="我给自进化的要求">
                <div className="system-section-head">
                  <h3>我说过的话</h3>
                  <span className="system-section-note">最近发给自进化的要求</span>
                </div>
                <div className="evolution-instruct evo-instruct">
                  <input
                    aria-label="给自进化的要求"
                    value={instruction}
                    onChange={(event) => setInstruction(event.target.value)}
                    placeholder="用自然语言告诉它你想改什么"
                  />
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy !== "" || !instruction.trim()}
                    onClick={() => {
                      const text = instruction.trim();
                      setInstruction("");
                      void act("instruct", { text });
                    }}
                  >
                    提交
                  </button>
                </div>
                {instructionFeed.length === 0 ? (
                  <p className="system-muted">还没有提过要求。</p>
                ) : (
                  <ul className="evo-instruction-list">
                    {instructionFeed.map((row, index) => (
                      <li key={`${row.when}-${index}`}>
                        <div>
                          <span className="evo-record-time">{fmtWhen(row.when)}</span>
                          <span className="evo-instruction-status">{row.status}</span>
                        </div>
                        <p>{row.text}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              {notice ? <p className="system-muted">{notice}</p> : null}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
