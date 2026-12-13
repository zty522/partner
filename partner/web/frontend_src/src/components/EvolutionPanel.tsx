// Evolution console: daemon status, timeline, candidates, applied changes,
// knowledge and explicit actions.  Data comes from /api/evolution; the daemon
// timeline is refreshed by SSE when available (polling fallback).  The panel is
// shared projection for web today and a future desktop shell.
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { EvolutionEvent, EvolutionSnapshot } from "../lib/api";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function fmtWhen(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

const STATUS_LABEL: Record<string, string> = {
  idle: "空闲",
  running: "运行中",
  waiting_user: "等待用户安静",
  paused: "已暂停",
  budget_exhausted: "预算耗尽",
  error: "错误",
  stopped: "已停止",
};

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
        const jobId = String(result.job_id || "");
        setNotice(jobId ? `已提交自进化任务：${jobId}` : `已执行：${action}`);
        await load();
      } catch (err) {
        setNotice(`执行失败：${errText(err)}`);
      } finally {
        setBusy("");
      }
    },
    [csrf, load],
  );

  if (!open) return null;
  const daemon = snapshot?.daemon;
  const timeline: EvolutionEvent[] = snapshot?.timeline || [];
  const candidates = snapshot?.candidates || [];
  const applied = snapshot?.applied || [];
  const knowledge = snapshot?.knowledge || [];
  const activeLearning = snapshot?.active_learning || [];
  const instructions = snapshot?.instructions || [];

  return (
    <div
      className="system-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="system-panel evolution-panel" role="dialog" aria-modal="true" aria-label="进化控制台">
        <header className="system-panel-head">
          <div className="system-panel-title">
            <h2>进化控制台</h2>
            <p>后台自进化状态、候选、已应用变更与知识 · 只读投影 + 显式动作</p>
          </div>
          <div className="system-head-actions">
            <button type="button" className="ghost" disabled={loading} onClick={() => void load()}>
              {loading ? "刷新中…" : "刷新"}
            </button>
            <button type="button" className="system-close" aria-label="关闭进化控制台" onClick={onClose}>
              ×
            </button>
          </div>
        </header>
        <div className="system-panel-body">
          {error ? (
            <div className="system-error">
              <span>进化控制台读取失败：{error}</span>
              <button type="button" className="ghost" onClick={() => void load()}>
                重试
              </button>
            </div>
          ) : null}
          {!snapshot && loading ? <p className="system-muted">正在读取进化状态…</p> : null}
          {snapshot ? (
            <>
              <section className="evolution-overview" aria-label="进化概览">
                <div>
                  <h3>现在的情况</h3>
                  <p>
                    后台进化当前{STATUS_LABEL[daemon?.status || ""] || "状态未知"}，
                    今日已完成 {daemon?.cycles_today ?? 0} 个 cycle（上限 {daemon?.budget?.max_cycles_per_day ?? 24}）。
                    候选池有 {snapshot.candidate_total ?? candidates.length} 项，已应用 {applied.length} 项，
                    知识 {knowledge.length} 条，主动学习记录 {activeLearning.length} 条。
                  </p>
                </div>
              </section>

              <section className="system-section" aria-label="daemon 状态">
                <div className="system-section-head">
                  <h3>后台 daemon</h3>
                  <span className="system-section-note">{daemon?.owner_id || "无 owner"}</span>
                </div>
                <div className="system-stats">
                  <div className="system-stat">
                    <span className="system-stat-label">状态</span>
                    <span className="system-stat-value">{STATUS_LABEL[daemon?.status || ""] || daemon?.status || "—"}</span>
                  </div>
                  <div className="system-stat">
                    <span className="system-stat-label">累计 cycle</span>
                    <span className="system-stat-value">{daemon?.cycles_completed ?? 0}</span>
                  </div>
                  <div className="system-stat">
                    <span className="system-stat-label">今日 cycle</span>
                    <span className="system-stat-value">
                      {daemon?.cycles_today ?? 0} / {daemon?.budget?.max_cycles_per_day ?? 24}
                    </span>
                  </div>
                  <div className="system-stat">
                    <span className="system-stat-label">最近 cycle</span>
                    <span className="system-stat-value">{fmtWhen(daemon?.last_cycle_at)}</span>
                  </div>
                </div>
                <div className="evolution-actions">
                  <button type="button" className="ghost" disabled={busy !== ""} onClick={() => void act("pause", { reason: "console" })}>
                    暂停
                  </button>
                  <button type="button" className="ghost" disabled={busy !== ""} onClick={() => void act("resume")}>
                    恢复
                  </button>
                  <button type="button" className="btn-primary" disabled={busy !== ""} onClick={() => void act("run_now")}>
                    立即运行
                  </button>
                </div>
                {notice ? <p className="system-muted">{notice}</p> : null}
                <div className="evolution-instruct">
                  <input
                    aria-label="给进化 daemon 的指令"
                    value={instruction}
                    onChange={(event) => setInstruction(event.target.value)}
                    placeholder="给后台进化的指令，例如：下一轮先跑 benchmark"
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
                    发送指令
                  </button>
                </div>
              </section>

              <section className="system-section" aria-label="候选 backlog">
                <div className="system-section-head">
                  <h3>候选 backlog</h3>
                  <span className="system-section-note">{snapshot.candidate_total ?? candidates.length} 项 · 按证据强度排序</span>
                </div>
                {candidates.length === 0 ? <p className="system-muted">暂无候选（前台使用后由后台刷新）。</p> : (
                  <ul className="evolution-list">
                    {candidates.map((row) => (
                      <li key={row.candidate_id}>
                        <div>
                          <strong>{row.title || row.candidate_id}</strong>
                          <span className="system-muted"> · {row.kind} · 分数 {row.score ?? "—"} · {row.status || "open"}</span>
                        </div>
                        {row.status === "open" ? (
                          <button
                            type="button"
                            className="ghost"
                            disabled={busy !== ""}
                            onClick={() => void act("approve", { kind: "backlog", target: row.candidate_id })}
                          >
                            审批通过
                          </button>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="system-section" aria-label="时间线">
                <div className="system-section-head">
                  <h3>时间线</h3>
                  <span className="system-section-note">daemon 事件与 checkpoint</span>
                </div>
                {timeline.length === 0 ? <p className="system-muted">暂无 daemon 事件。</p> : (
                  <ul className="evolution-timeline">
                    {[...timeline].reverse().slice(0, 30).map((row, index) => (
                      <li key={`${row.seq ?? index}-${row.event ?? ""}`}>
                        <span className="system-muted">{fmtWhen(row.at)}</span>{" "}
                        <strong>{row.event || "event"}</strong>
                        {row.cycle ? <span className="system-muted"> · cycle {row.cycle}</span> : null}
                        {row.reason ? <span className="system-muted"> · {String(row.reason)}</span> : null}
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="system-section" aria-label="已应用变更">
                <div className="system-section-head">
                  <h3>已应用变更</h3>
                  <span className="system-section-note">production apply 回执</span>
                </div>
                {applied.length === 0 ? <p className="system-muted">暂无生产应用回执。</p> : (
                  <ul className="evolution-list">
                    {applied.map((row) => (
                      <li key={row.candidate_id}>
                        <div>
                          <strong>{row.candidate_id}</strong>
                          <span className="system-muted">
                            {" "}
                            · {row.production_effective ? "已生效" : row.rolled_back ? "已回滚" : "未生效"}
                            {row.benchmark_ok ? " · benchmark 通过" : ""}
                          </span>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="system-section" aria-label="知识与主动学习">
                <div className="system-section-head">
                  <h3>知识与主动学习</h3>
                  <span className="system-section-note">公开知识 + 候选（候选需审批）</span>
                </div>
                {knowledge.length === 0 && activeLearning.length === 0 ? (
                  <p className="system-muted">暂无知识条目或主动学习候选。</p>
                ) : (
                  <ul className="evolution-list">
                    {knowledge.map((row) => (
                      <li key={"kb-" + row.id}>
                        <strong>{row.title || row.id}</strong>
                        <span className="system-muted"> · v{row.version ?? 1}</span>
                      </li>
                    ))}
                    {activeLearning.map((row) => (
                      <li key={"al-" + row.candidate_id}>
                        <strong>{row.title || row.candidate_id}</strong>
                        <span className="system-muted"> · {row.status || "candidate"}（等待审批）</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              {instructions.length ? (
                <section className="system-section" aria-label="指令">
                  <div className="system-section-head">
                    <h3>最近指令</h3>
                  </div>
                  <ul className="evolution-list">
                    {instructions.slice(-5).reverse().map((row, index) => {
                      const text = String(row.instruction || "");
                      return (
                        <li key={`${row.at ?? index}`}>
                          <span className="system-muted">{fmtWhen(row.at)}</span>
                          {text.length > 180 ? (
                            <details className="evolution-instruction">
                              <summary>{text.slice(0, 180)}…</summary>
                              <p>{text}</p>
                            </details>
                          ) : (
                            <> · {text}</>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ) : null}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
