// Data / Evaluation / Safety / Desktop bases browser (P2, 2026-12-17).
// Real APIs only: /api/data/*, /api/eval/*, /api/safety/*, /api/desktop/*.
import { useCallback, useEffect, useState } from "react";

type Json = Record<string, unknown>;

async function getJson(path: string): Promise<Json> {
  const response = await fetch(path, { credentials: "same-origin" });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error((body as Json).error as string || `HTTP ${response.status}`);
  return body as Json;
}

async function postJson(path: string, csrf: string, body: Json): Promise<Json> {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRF": csrf },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error((data as Json).error as string || `HTTP ${response.status}`);
  return data as Json;
}

function Pretty({ value, testId }: { value: unknown; testId?: string }) {
  return (
    <pre data-testid={testId} style={{ margin: "6px 0 0", padding: 8, background: "#f9fafb", border: "1px solid #e5e7eb", borderRadius: 8, fontSize: 11.5, maxHeight: 220, overflow: "auto", whiteSpace: "pre-wrap" }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function KV({ rows }: { rows: Array<[string, unknown]> }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 6, marginTop: 6 }}>
      {rows.map(([k, v]) => (
        <div key={k} style={{ border: "1px solid #e5e7eb", borderRadius: 8, padding: "5px 8px", background: "#fbfcfd", fontSize: 12 }}>
          <span style={{ color: "#6b7280" }}>{k}：</span>
          <strong>{typeof v === "object" ? JSON.stringify(v) : String(v)}</strong>
        </div>
      ))}
    </div>
  );
}

const TABS = [
  { id: "data", label: "数据" },
  { id: "eval", label: "评测" },
  { id: "safety", label: "安全" },
  { id: "desktop", label: "桌面/远程" },
] as const;

export function Bases({ csrf }: { csrf: string }) {
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("data");
  const [dataStatus, setDataStatus] = useState<Json | null>(null);
  const [dataQuality, setDataQuality] = useState<Json | null>(null);
  const [search, setSearch] = useState("");
  const [searchResult, setSearchResult] = useState<Json | null>(null);
  const [backups, setBackups] = useState<Json | null>(null);
  const [evalSuites, setEvalSuites] = useState<Json | null>(null);
  const [evalRuns, setEvalRuns] = useState<Json | null>(null);
  const [evalResult, setEvalResult] = useState<Json | null>(null);
  const [safety, setSafety] = useState<Json | null>(null);
  const [safetyAudit, setSafetyAudit] = useState<Json | null>(null);
  const [killReason, setKillReason] = useState("");
  const [desktop, setDesktop] = useState<Json | null>(null);
  const [remote, setRemote] = useState<Json | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const load = useCallback(async (which: (typeof TABS)[number]["id"]) => {
    setError("");
    try {
      if (which === "data") {
        const [s, q, b] = await Promise.all([
          getJson("/api/data/status"),
          getJson("/api/data/quality?no_file_hashes=1"),
          getJson("/api/data/backups").catch(() => ({ backups: [] })),
        ]);
        setDataStatus(s); setDataQuality(q); setBackups(b);
      } else if (which === "eval") {
        const [suites, runs] = await Promise.all([
          getJson("/api/eval/suites"),
          getJson("/api/eval/runs?limit=10"),
        ]);
        setEvalSuites(suites); setEvalRuns(runs);
      } else if (which === "safety") {
        const [status, audit] = await Promise.all([
          getJson("/api/safety/status"),
          getJson("/api/safety/audit?limit=15").catch(() => ({ events: [] })),
        ]);
        setSafety(status); setSafetyAudit(audit);
      } else {
        const [d, r] = await Promise.all([
          getJson("/api/desktop/status"),
          getJson("/api/desktop/remote/status").catch(() => ({ remote: { state: "unconfigured" } })),
        ]);
        setDesktop(d); setRemote(r);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => { void load(tab); }, [load, tab]);

  const runSearch = async () => {
    setError(""); setBusy("search");
    try { setSearchResult(await getJson(`/api/data/search?q=${encodeURIComponent(search)}&limit=20`)); }
    catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(""); }
  };
  const runBackup = async () => {
    setError(""); setBusy("backup");
    try {
      const created = await postJson("/api/data/backup", csrf, { label: "ui" });
      setBackups(await getJson("/api/data/backups"));
      setEvalResult(null);
      setError(`备份完成：${String(created.backup_id || created.id || "ok")}`);
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(""); }
  };
  const runGate = async (suiteId: string, version?: number) => {
    setError(""); setBusy(`gate:${suiteId}`);
    try { setEvalResult(await postJson("/api/eval/run-and-gate", csrf, { suite_id: suiteId, version })); }
    catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(""); }
  };
  const toggleKill = async (engage: boolean) => {
    setError(""); setBusy("kill");
    try {
      await postJson("/api/safety/kill-switch", csrf, engage ? { engage: true, reason: killReason || "ui emergency stop" } : { engage: false });
      setKillReason("");
      await load("safety");
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(""); }
  };

  const suites = (evalSuites?.suites as Array<Record<string, unknown>>) || [];
  const runs = (evalRuns?.runs as Array<Record<string, unknown>>) || [];
  const backupRows = (backups?.backups as Array<Record<string, unknown>>) || [];
  const safetyCfg = (safety?.safety as Json) || {};
  const killState = (safetyCfg.kill_switch as Json) || {};

  return (
    <div className="bases-page" data-testid="bases-page" style={{ display: "flex", flexDirection: "column", gap: 10, padding: "14px 22px 22px", overflowY: "auto", height: "100%" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0, fontSize: 17 }}>数据 · 评测 · 安全</h2>
        <div role="tablist" aria-label="底座视图" style={{ display: "flex", gap: 4 }}>
          {TABS.map((item) => (
            <button key={item.id} type="button" role="tab" aria-selected={tab === item.id} data-testid={`bases-tab-${item.id}`} className={"ghost" + (tab === item.id ? " active" : "")} onClick={() => setTab(item.id)} style={tab === item.id ? { fontWeight: 700 } : undefined}>{item.label}</button>
          ))}
        </div>
        <button type="button" className="ghost" onClick={() => void load(tab)} style={{ marginLeft: "auto" }}>刷新</button>
      </div>
      {error ? <div role="alert" data-testid="bases-error" style={{ color: error.startsWith("备份完成") ? "#15803d" : "#b91c1c", fontSize: 12 }}>{error}</div> : null}

      {tab === "data" ? (
        <section data-testid="bases-data">
          <div style={{ fontSize: 12, color: "#374151" }}>统一数据索引（会话/消息/任务/工具/子 Agent/审批/claim-verdict/评测结果）；原始存储不变；支持检索、lineage、导出、备份恢复、质量与脱敏。</div>
          {dataStatus ? <KV rows={[["已初始化", dataStatus.initialized], ["schema", dataStatus.schema], ["记录数", JSON.stringify(dataStatus.counts || {})], ["FTS", dataStatus.fts ? "on" : "off"]]} /> : <p style={{ fontSize: 12 }}>加载中…</p>}
          <div style={{ display: "flex", gap: 6, marginTop: 8, flexWrap: "wrap" }}>
            <input aria-label="数据检索" placeholder="检索记录（关键词 / 类型）" value={search} onChange={(e) => setSearch(e.target.value)} style={{ flex: "1 1 240px", padding: "6px 9px", border: "1px solid #d1d5db", borderRadius: 8 }} />
            <button type="button" className="btn-primary" data-testid="data-search-btn" disabled={busy === "search"} onClick={() => void runSearch()}>检索</button>
            <button type="button" className="ghost" data-testid="data-backup-btn" disabled={busy === "backup"} onClick={() => void runBackup()}>创建备份</button>
          </div>
          {searchResult ? <Pretty value={searchResult} testId="data-search-result" /> : null}
          {dataQuality ? <Pretty value={{ ok: dataQuality.ok, strict_ok: dataQuality.strict_ok, issues: dataQuality.issues, counts: dataQuality.counts }} testId="data-quality" /> : null}
          {backupRows.length ? <Pretty value={backupRows.map((b) => ({ id: b.backup_id || b.id, created_at: b.created_at, verified: b.verified, bytes: b.bytes }))} testId="data-backups" /> : null}
        </section>
      ) : null}

      {tab === "eval" ? (
        <section data-testid="bases-eval">
          <div style={{ fontSize: 12, color: "#374151" }}>版本化评测集 + 确定性检查/回放/统计；结果带 trace/成本/时长；对比、回归与 CI gate。cf-gate 只作为证据门适配器。</div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 8 }}>
            {suites.map((s) => (
              <div key={String(s.suite_id)} style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", border: "1px solid #e5e7eb", borderRadius: 8, padding: "6px 8px", fontSize: 12 }}>
                <strong>{String(s.suite_id)}</strong>
                <span style={{ color: "#6b7280" }}>v{String(s.suite_version ?? s.latest_version ?? s.version ?? "?")} · {String(s.check_count ?? s.checks ?? "?")} checks</span>
                <button type="button" className="ghost" data-testid={`eval-gate-${String(s.suite_id)}`} disabled={busy === `gate:${String(s.suite_id)}`} onClick={() => void runGate(String(s.suite_id))} style={{ marginLeft: "auto" }}>运行并门禁</button>
              </div>
            ))}
            {!suites.length ? <p style={{ fontSize: 12, color: "#6b7280" }}>暂无评测集（加载中或未注册）。</p> : null}
          </div>
          {evalResult ? <Pretty value={{ run_id: (evalResult.run as Json)?.run_id, verdict: (evalResult.decision as Json)?.verdict, reasons: (evalResult.decision as Json)?.reasons, pass_rate: (evalResult.run as Json)?.pass_rate }} testId="eval-result" /> : null}
          {runs.length ? <Pretty value={runs.map((r) => ({ run_id: r.run_id, suite_id: r.suite_id, version: r.version, verdict: r.verdict, pass_rate: r.pass_rate }))} testId="eval-runs" /> : null}
        </section>
      ) : null}

      {tab === "safety" ? (
        <section data-testid="bases-safety">
          <div style={{ fontSize: 12, color: "#374151" }}>统一策略（主/子 Agent 共用最小权限）、审批底线、沙箱、注入/恶意输出防护、密钥/日志脱敏、审计哈希链、预算/速率上限、紧急停止、远程/外泄与完整性。</div>
          {safety ? <KV rows={[["策略", safetyCfg.policy ? "已加载" : "—"], ["急停", killState.engaged ? "已触发（紧急停止）" : "未触发"], ["审计", JSON.stringify(safetyCfg.audit || {})], ["预算", JSON.stringify(safetyCfg.budget || {})], ["远程", JSON.stringify(safetyCfg.remote || {})]]} /> : <p style={{ fontSize: 12 }}>加载中…</p>}
          <div style={{ display: "flex", gap: 6, marginTop: 8, flexWrap: "wrap" }}>
            <input aria-label="急停原因" placeholder="急停原因（触发紧急停止必填）" value={killReason} onChange={(e) => setKillReason(e.target.value)} style={{ flex: "1 1 240px", padding: "6px 9px", border: "1px solid #d1d5db", borderRadius: 8 }} />
            <button type="button" className="ghost" data-testid="safety-kill" disabled={busy === "kill" || Boolean(killState.engaged)} onClick={() => void toggleKill(true)} style={{ color: "#b91c1c" }}>紧急停止</button>
            <button type="button" className="ghost" data-testid="safety-release" disabled={busy === "kill" || !killState.engaged} onClick={() => void toggleKill(false)}>解除急停</button>
          </div>
          {safetyAudit ? <Pretty value={safetyAudit} testId="safety-audit" /> : null}
        </section>
      ) : null}

      {tab === "desktop" ? (
        <section data-testid="bases-desktop">
          <div style={{ fontSize: 12, color: "#374151" }}>本地优先：桌面端启动本机核心；远程 Partner 是显式可选扩展（loopback + 隧道），未配置/断开/失败显式提示，不静默降级。</div>
          {desktop ? <Pretty value={desktop} testId="desktop-status" /> : <p style={{ fontSize: 12 }}>加载中…</p>}
          {remote ? <Pretty value={remote} testId="remote-status" /> : null}
        </section>
      ) : null}
    </div>
  );
}

export default Bases;
