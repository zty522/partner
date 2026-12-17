// Sub-agent HUD page (P3, 2026-12-17): native async subagents + parent approval.
//
// Polls GET /api/subagents (children + parents + approvals + server_time) and
// renders SubagentTimeline; supports spawn, approve/reject (with reason and
// feedback; high-risk requires actor=human), interrupt/cancel, and clicking a
// node opens the child's messages/result (child session detail).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SubagentTimeline } from "../components/SubagentTimeline";
import type { SubagentApproval, SubagentRow } from "../components/SubagentTimeline";

type Snapshot = {
  subagents?: SubagentRow[];
  parents?: Array<{ name: string; working?: boolean; active_children?: number; waiting_approval?: number }>;
  approvals?: SubagentApproval[];
  server_time?: number;
  capacity?: { active?: number; max_active?: number; max_depth?: number };
};

type ChildDetail = {
  subagent?: SubagentRow;
  messages?: Array<Record<string, unknown>>;
  result?: string;
  audit?: Array<Record<string, unknown>>;
};

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { credentials: "same-origin", ...init });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = (body as { error?: string }).error || `HTTP ${response.status}`;
    throw new Error(message);
  }
  return body as T;
}

export function Subagents({ csrf }: { csrf: string }) {
  const [snapshot, setSnapshot] = useState<Snapshot>({});
  const [error, setError] = useState("");
  const [deciding, setDeciding] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState<string>("");
  const [detail, setDetail] = useState<ChildDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [prompt, setPrompt] = useState("");
  const [title, setTitle] = useState("");
  const [spawnError, setSpawnError] = useState("");
  const [spawning, setSpawning] = useState(false);
  const alive = useRef(true);

  const refresh = useCallback(async () => {
    try {
      const next = await jsonFetch<Snapshot>("/api/subagents?include_audit=0");
      if (!alive.current) return;
      setSnapshot(next);
      setError("");
    } catch (err) {
      if (!alive.current) return;
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void refresh();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, 2000);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, [refresh]);

  const post = useCallback(async (path: string, body: Record<string, unknown>, key?: string) => {
    if (key) setBusy((prev) => ({ ...prev, [key]: true }));
    try {
      await jsonFetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF": csrf },
        body: JSON.stringify(body),
      });
      setError("");
      await refresh();
      if (selected) {
        const next = await jsonFetch<ChildDetail>(`/api/subagents/${encodeURIComponent(selected)}`);
        if (alive.current) setDetail(next);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (key) {
        setBusy((prev) => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
      }
    }
  }, [csrf, refresh, selected]);

  const decide = useCallback(
    async (approvalId: string, approve: boolean, options: { actor: "parent" | "human"; reason?: string; feedback?: string }) => {
      setDeciding((prev) => ({ ...prev, [approvalId]: true }));
      try {
        await jsonFetch(`/api/subagents/approvals/${encodeURIComponent(approvalId)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF": csrf },
          body: JSON.stringify({
            approve,
            actor: options.actor,
            reason: options.reason || "",
            feedback: options.feedback || "",
            continue_child: Boolean(!approve && options.feedback),
          }),
        });
        setError("");
        await refresh();
        if (selected) {
          const next = await jsonFetch<ChildDetail>(`/api/subagents/${encodeURIComponent(selected)}`);
          if (alive.current) setDetail(next);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setDeciding((prev) => {
          const next = { ...prev };
          delete next[approvalId];
          return next;
        });
      }
    },
    [csrf, refresh, selected],
  );

  const selectRow = useCallback(async (row: SubagentRow) => {
    const name = String(row.name || row.id || "");
    if (!name) return;
    setSelected(name);
    setDetailError("");
    setDetail(null);
    try {
      const next = await jsonFetch<ChildDetail>(`/api/subagents/${encodeURIComponent(name)}`);
      if (alive.current) setDetail(next);
    } catch (err) {
      if (alive.current) setDetailError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const spawn = useCallback(async () => {
    const text = prompt.trim();
    if (!text) return;
    setSpawning(true);
    setSpawnError("");
    try {
      await jsonFetch("/api/subagents", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF": csrf },
        body: JSON.stringify({ prompt: text, title: title.trim(), actor: "parent" }),
      });
      setPrompt("");
      setTitle("");
      await refresh();
    } catch (err) {
      setSpawnError(err instanceof Error ? err.message : String(err));
    } finally {
      setSpawning(false);
    }
  }, [csrf, prompt, refresh, title]);

  const rows = snapshot.subagents || [];
  const approvals = snapshot.approvals || [];
  const capacity = snapshot.capacity || {};
  const parents = snapshot.parents || [];
  const parentWorking = useMemo(
    () => rows.some((row) => ["queued", "running", "waiting"].includes(String(row.status || ""))),
    [rows],
  );
  const messages = detail?.messages || [];

  return (
    <div className="subagents-page" data-testid="subagents-page" style={{ display: "flex", flexDirection: "column", gap: 12, padding: "14px 22px 22px", overflowY: "auto", height: "100%" }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0, fontSize: 17 }}>子 Agent 时间线</h2>
        <span style={{ color: "#6b7280", fontSize: 12 }}>
          {rows.length} 个子 Agent · 活跃 {capacity.active ?? 0}/{capacity.max_active ?? 8} · 最大深度 {capacity.max_depth ?? 1}
        </span>
        <span style={{ color: "#6b7280", fontSize: 12 }}>待父/人工审批 {approvals.length}</span>
        <button type="button" className="ghost" onClick={() => void refresh()} style={{ marginLeft: "auto" }}>刷新</button>
      </div>
      {error ? (
        <div role="alert" data-testid="subagents-error" style={{ color: "#b91c1c", fontSize: 12 }}>子 Agent 状态读取失败：{error}</div>
      ) : null}
      <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
        <input
          aria-label="子 Agent 任务"
          placeholder="给子 Agent 的任务（并行执行；父会话不阻塞）"
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          style={{ flex: "1 1 320px", minWidth: 240, padding: "6px 9px", border: "1px solid #d1d5db", borderRadius: 8 }}
        />
        <input
          aria-label="子 Agent 标题"
          placeholder="标题（可选）"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          style={{ width: 160, padding: "6px 9px", border: "1px solid #d1d5db", borderRadius: 8 }}
        />
        <button type="button" className="btn-primary" data-testid="subagent-spawn" disabled={spawning || !prompt.trim()} onClick={() => void spawn()}>
          {spawning ? "启动中…" : "启动子 Agent"}
        </button>
        {spawnError ? <span style={{ color: "#b91c1c", fontSize: 12 }}>启动失败：{spawnError}</span> : null}
      </div>
      <SubagentTimeline
        subagents={rows}
        approvals={approvals}
        parents={parents}
        serverTime={snapshot.server_time}
        disconnected={Boolean(error)}
        deciding={deciding}
        onApprove={(id, options) => void decide(id, true, options)}
        onReject={(id, options) => void decide(id, false, options)}
        onInterrupt={(name) => void post(`/api/subagents/${encodeURIComponent(name)}/interrupt`, {}, `interrupt:${name}`)}
        onCancel={(name) => void post(`/api/subagents/${encodeURIComponent(name)}/cancel`, {}, `cancel:${name}`)}
        onSelect={(row) => void selectRow(row)}
        parentWorking={parentWorking}
      />
      {selected ? (
        <section className="subagent-detail" data-testid="subagent-detail" style={{ border: "1px solid #e5e7eb", borderRadius: 10, padding: "10px 12px", background: "#fff" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong>{selected}</strong>
            <span style={{ color: "#6b7280", fontSize: 12 }}>子会话消息与结果</span>
            <button type="button" className="ghost" onClick={() => { setSelected(""); setDetail(null); setDetailError(""); }} style={{ marginLeft: "auto" }}>关闭</button>
            <button type="button" className="ghost" data-testid="subagent-retry" onClick={() => void post(`/api/subagents/${encodeURIComponent(selected)}/retry`, {})}>重试</button>
            <button type="button" className="ghost" data-testid="subagent-close" onClick={() => void post(`/api/subagents/${encodeURIComponent(selected)}/close`, {})}>关闭子任务</button>
            {busy[`interrupt:${selected}`] ? <span style={{ fontSize: 12, color: "#6b7280" }}>处理中…</span> : null}
          </div>
          {detailError ? <div style={{ color: "#b91c1c", fontSize: 12 }}>{detailError}</div> : null}
          {detail?.subagent ? (
            <div style={{ fontSize: 12, color: "#374151", marginTop: 6 }}>
              状态：{String(detail.subagent.status || "")} · 尝试 {detail.subagent.attempt ?? 1}
              {detail.subagent.error ? ` · 错误：${detail.subagent.error}` : ""}
              {detail.subagent.result_preview ? ` · 结果：${detail.subagent.result_preview}` : ""}
            </div>
          ) : null}
          {detail?.result ? (
            <pre data-testid="subagent-result" style={{ whiteSpace: "pre-wrap", fontSize: 12, background: "#f9fafb", padding: 8, borderRadius: 8 }}>{detail.result}</pre>
          ) : null}
          {messages.length ? (
            <ol style={{ margin: "8px 0 0", paddingLeft: 18, fontSize: 12, display: "flex", flexDirection: "column", gap: 4 }}>
              {messages.map((message, index) => (
                <li key={index} data-testid="subagent-message">
                  <strong>{String(message.role || message.kind || "msg")}</strong>
                  {": "}
                  {String(message.text || message.content || message.preview || "").slice(0, 600)}
                </li>
              ))}
            </ol>
          ) : (
            <p style={{ color: "#6b7280", fontSize: 12 }}>暂无消息（子 Agent 可能尚未运行或消息已被截断）。</p>
          )}
        </section>
      ) : null}
    </div>
  );
}

export default Subagents;
