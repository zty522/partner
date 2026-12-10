// System panel: a single full-screen overlay opened from the top bar.  It reads
// the live backend snapshot on every open (architecture layers + budgets vs.
// baseline, installable components, frozen contract, runtime counts and recent
// agent teams) and runs the architecture check only when the user asks for it.
// Every fetch failure renders an inline error block instead of a blank panel.
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";
import { TaskGraphs } from "./TaskGraphs";
import type {
  ArchCheck,
  ArchComponent,
  ArchSnapshot,
  TeamRecord,
  TeamTask,
} from "../lib/api";

// The backend (GET /api/arch) owns the layer labels and budget names; these
// fallbacks only cover an older backend that has not been restarted yet.
const LAYER_FALLBACK: { key: string; label: string; sub: string }[] = [
  { key: "kernel", label: "内核", sub: "kernel · 最底层，禁止向上依赖" },
  { key: "capability", label: "能力", sub: "capability · 可替换能力与编排组件" },
  { key: "domain", label: "领域", sub: "domain · 领域知识与数据" },
  { key: "product", label: "产品", sub: "product · 事件流、交付、证据与门禁" },
  { key: "flows", label: "流程", sub: "flows · 声明式事件流配方" },
  { key: "web", label: "界面", sub: "web · 唯一 Web 入口与组合根" },
];

const BUDGET_FALLBACK: { key: string; label: string }[] = [
  { key: "kernel_upward", label: "内核向上依赖" },
  { key: "kernel_upward_module_level", label: "内核模块级向上" },
  { key: "kernel_upward_deferred", label: "内核延迟向上" },
  { key: "import_time_cycles", label: "导入期包环" },
  { key: "package_cycles", label: "包环总数" },
];

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function fmtWhen(value?: string | number | null): string {
  if (value === null || value === undefined || value === "") return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fmtNum(value: number | undefined): string {
  return typeof value === "number" ? String(value) : "—";
}

function statusLabel(status?: string | null): string {
  switch (status) {
    case "done":
    case "completed":
    case "ok":
      return "完成";
    case "failed":
    case "error":
      return "失败";
    case "running":
    case "active":
      return "进行中";
    case "pending":
    case "queued":
      return "排队";
    case "cancelled":
    case "canceled":
      return "取消";
    default:
      return status || "未知";
  }
}

function statusClass(status?: string | null): string {
  switch (status) {
    case "done":
    case "completed":
    case "ok":
      return "is-ok";
    case "failed":
    case "error":
      return "is-bad";
    case "running":
    case "active":
      return "is-busy";
    default:
      return "is-idle";
  }
}

function taskSummary(tasks: TeamTask[]): string {
  const done = tasks.filter((task) => task.status === "done").length;
  const failed = tasks.filter((task) => task.status === "failed").length;
  return `任务 ${tasks.length} · 完成 ${done} · 失败 ${failed}`;
}

function excerpt(text: string | null | undefined, limit = 300): string {
  const value = (text || "").trim();
  if (!value) return "";
  return value.length > limit ? `${value.slice(0, limit)}…` : value;
}

function StatTile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="system-stat">
      <span className="system-stat-value">{value}</span>
      <span className="system-stat-label">{label}</span>
      {hint ? <span className="system-stat-hint">{hint}</span> : null}
    </div>
  );
}

function Chip({ children, mono }: { children: string; mono?: boolean }) {
  return <span className={"system-chip" + (mono ? " mono" : "")}>{children}</span>;
}

function ComponentCard({ component }: { component: ArchComponent }) {
  return (
    <article className="system-component">
      <div className="system-component-head">
        <code className="system-component-name">{component.name}</code>
        <span className="system-kind">{component.kind}</span>
        <span className="system-component-version">v{component.version}</span>
      </div>
      <p className="system-component-summary">{component.summary}</p>
      {component.provides.length > 0 ? (
        <div className="system-chips">
          {component.provides.map((provide) => (
            <Chip key={provide}>{provide}</Chip>
          ))}
        </div>
      ) : null}
    </article>
  );
}

function TeamRow({ team }: { team: TeamRecord }) {
  return (
    <details className="system-team">
      <summary className="system-team-head">
        <code className="system-team-id">{team.team_id}</code>
        <span className={"system-status " + statusClass(team.status)}>
          {statusLabel(team.status)}
        </span>
        <span className="system-team-meta">
          {fmtWhen(team.created_at)} · {taskSummary(team.tasks)}
          {team.model ? ` · ${team.model}` : ""}
        </span>
        <span className="system-caret">展开</span>
      </summary>
      <div className="system-team-body">
        {team.tasks.length === 0 ? (
          <p className="system-muted">该团队没有任务记录。</p>
        ) : (
          team.tasks.map((task) => (
            <div className="system-task" key={task.task_id}>
              <div className="system-task-head">
                <code className="system-task-id">{task.task_id}</code>
                <span className={"system-status " + statusClass(task.status)}>
                  {statusLabel(task.status)}
                </span>
                {task.role ? <span className="system-task-sid">{task.role}</span> : null}
                {task.session_id ? (
                  <span className="system-task-sid">{task.session_id}</span>
                ) : null}
              </div>
              {task.error ? <p className="system-task-error">{task.error}</p> : null}
              {task.result ? (
                <p className="system-task-result">{excerpt(task.result)}</p>
              ) : (
                <p className="system-muted">（暂无 result）</p>
              )}
            </div>
          ))
        )}
      </div>
    </details>
  );
}

export function SystemPanel({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [snapshot, setSnapshot] = useState<ArchSnapshot | null>(null);
  const [archError, setArchError] = useState("");
  const [loadingArch, setLoadingArch] = useState(false);
  const [teams, setTeams] = useState<TeamRecord[]>([]);
  const [teamsError, setTeamsError] = useState("");
  const [loadingTeams, setLoadingTeams] = useState(false);
  const [check, setCheck] = useState<ArchCheck | null>(null);
  const [checkError, setCheckError] = useState("");
  const [checking, setChecking] = useState(false);

  const loadArch = useCallback(async () => {
    setLoadingArch(true);
    setArchError("");
    try {
      setSnapshot(await api.arch());
    } catch (err) {
      setArchError(errText(err));
    } finally {
      setLoadingArch(false);
    }
  }, []);

  const loadTeams = useCallback(async () => {
    setLoadingTeams(true);
    setTeamsError("");
    try {
      const result = await api.teams(20);
      setTeams(Array.isArray(result.teams) ? result.teams : []);
    } catch (err) {
      setTeamsError(errText(err));
    } finally {
      setLoadingTeams(false);
    }
  }, []);

  // Read fresh data on every open; keep a previous check result out of the way.
  useEffect(() => {
    if (!open) return;
    setCheck(null);
    setCheckError("");
    void loadArch();
    void loadTeams();
  }, [open, loadArch, loadTeams]);

  // Esc closes the panel; click on the backdrop is handled below.
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const runCheck = useCallback(async () => {
    setChecking(true);
    setCheckError("");
    try {
      setCheck(await api.archCheck());
    } catch (err) {
      setCheck(null);
      setCheckError(errText(err));
    } finally {
      setChecking(false);
    }
  }, []);

  const layerDefs = useMemo(
    () => (snapshot?.layer_defs?.length ? snapshot.layer_defs : LAYER_FALLBACK),
    [snapshot],
  );

  const budgetRows = useMemo(() => {
    if (!snapshot) return [];
    const budgets = snapshot.layers.budgets || {};
    const baseline = snapshot.baseline || {};
    const rows = snapshot.budget_rows?.length
      ? snapshot.budget_rows.map((row) => ({ key: row.key, label: row.label }))
      : BUDGET_FALLBACK;
    return rows
      .filter((row) => row.key in budgets || row.key in baseline)
      .map((row) => ({
        ...row,
        budget: budgets[row.key] ?? snapshot.budget_rows?.find((r) => r.key === row.key)?.value,
        baseline: baseline[row.key] as number | undefined,
      }));
  }, [snapshot]);

  if (!open) return null;

  const checkOutput = check ? check.output.slice(-2000) : "";
  const checkStderr = check ? check.stderr.slice(-2000) : "";
  const kernelShare =
    typeof snapshot?.baseline.kernel_share === "number"
      ? `${(snapshot.baseline.kernel_share * 100).toFixed(1)}%`
      : "—";

  return (
    <div
      className="system-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="system-panel"
        role="dialog"
        aria-modal="true"
        aria-label="系统面板"
      >
        <header className="system-panel-head">
          <div className="system-panel-title">
            <h2>系统面板</h2>
            <p>
              后端位置、架构、组件、契约、任务图 · 数据来自实时接口，后端变了重新打开即更新
            </p>
          </div>
          <div className="system-head-actions">
            <button
              type="button"
              className="ghost"
              disabled={loadingArch || loadingTeams}
              onClick={() => {
                void loadArch();
                void loadTeams();
              }}
            >
              {loadingArch || loadingTeams ? "刷新中…" : "刷新"}
            </button>
            <button
              type="button"
              className="system-close"
              aria-label="关闭系统面板"
              onClick={onClose}
            >
              ×
            </button>
          </div>
        </header>

        <div className="system-panel-body">
          {archError ? (
            <div className="system-error">
              <span>系统架构读取失败：{archError}</span>
              <button type="button" className="ghost" onClick={() => void loadArch()}>
                重试
              </button>
            </div>
          ) : null}

          {!snapshot && loadingArch ? (
            <p className="system-muted">正在读取系统架构…</p>
          ) : null}

          {snapshot ? (
            <>
              {/* ---------- 概览 ---------- */}
              <section className="system-section" aria-label="概览">
                <div className="system-section-head">
                  <h3>概览</h3>
                  <span className="system-section-note">
                    {snapshot.backend?.label
                      ? `后端：${snapshot.backend.label}`
                      : "后端位置来自 /api/session"}
                  </span>
                </div>
                <div className="system-stats">
                  <StatTile
                    label="后端位置"
                    value={snapshot.backend?.label || "—"}
                    hint={
                      snapshot.backend
                        ? `${snapshot.backend.hostname} · ${snapshot.backend.os}`
                        : undefined
                    }
                  />
                  <StatTile
                    label="访问地址"
                    value={snapshot.backend?.address || "—"}
                    hint={snapshot.backend ? `Python ${snapshot.backend.python}` : undefined}
                  />
                  <StatTile
                    label="组件 components"
                    value={String(snapshot.components.length)}
                    hint="partner/components"
                  />
                  <StatTile
                    label="契约 schemas"
                    value={String((snapshot.schemas || []).length)}
                    hint="partner/spec/schemas"
                  />
                  <StatTile label="流程 flows" value={String(snapshot.flows.length)} />
                  <StatTile label="工具 tools" value={String(snapshot.tools.length)} />
                </div>
                <p className="system-muted">
                  这一页是产品的运行详情：用户和自进化可以直接看到当前架构、可替换组件与
                  机器可读契约。后端升级后刷新/重新打开即可，无需改前端。
                </p>
              </section>

              {/* ---------- 架构 ---------- */}
              <section className="system-section" aria-label="架构">
                <div className="system-section-head">
                  <h3>架构</h3>
                  <span className="system-section-note">
                    共 {snapshot.components.length} 个组件 · {snapshot.flows.length} 条流程
                  </span>
                </div>

                <div className="system-layer-table">
                  <div className="system-layer-row head">
                    <span>层</span>
                    <span>层号</span>
                    <span>包数</span>
                    <span>包</span>
                  </div>
                  {layerDefs.map((def) => {
                    const packages = snapshot.layers.packages[def.key] || [];
                    const level = snapshot.layers.layers[def.key];
                    return (
                      <div className="system-layer-row" key={def.key}>
                        <span className="system-layer-name" title={def.sub}>
                          {def.label}
                        </span>
                        <span className="system-layer-no">
                          L{typeof level === "number" ? level : "—"}
                        </span>
                        <span className="system-layer-count">{packages.length} 个</span>
                        <div className="system-layer-pkgs system-chips">
                          {packages.length === 0 ? (
                            <span className="system-muted">（无）</span>
                          ) : (
                            packages.map((name) => (
                              <Chip key={name} mono>
                                {name}
                              </Chip>
                            ))
                          )}
                        </div>
                      </div>
                    );
                  })}
                  {(snapshot.layers.packages.legacy || []).length > 0 ? (
                    <div className="system-layer-row legacy">
                      <span className="system-layer-name">未分层</span>
                      <span className="system-layer-no">—</span>
                      <span className="system-layer-count">
                        {snapshot.layers.packages.legacy.length} 个
                      </span>
                      <div className="system-layer-pkgs system-chips">
                        {snapshot.layers.packages.legacy.map((name) => (
                          <Chip key={name} mono>
                            {name}
                          </Chip>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>

                <h4 className="system-subhead">预算 vs 基线</h4>
                <div className="system-budget">
                  <div className="system-budget-row head">
                    <span>指标</span>
                    <span>预算</span>
                    <span>基线</span>
                  </div>
                  {budgetRows.map((row) => (
                    <div className="system-budget-row" key={row.key}>
                      <span>{row.label}</span>
                      <span className="system-budget-value">{fmtNum(row.budget)}</span>
                      <span className="system-budget-value">{fmtNum(row.baseline)}</span>
                    </div>
                  ))}
                  <div className="system-budget-row">
                    <span>内核代码占比</span>
                    <span className="system-budget-value">≤ 20%</span>
                    <span className="system-budget-value">{kernelShare}</span>
                  </div>
                </div>
                <p className="system-muted">
                  遗留边 {fmtNum(snapshot.baseline.legacy_edges_total)} 条 · 违规{" "}
                  {fmtNum(snapshot.baseline.violations_total)} 项
                </p>

                <div className="system-check">
                  <button
                    type="button"
                    className="btn-primary system-check-btn"
                    disabled={checking}
                    onClick={() => void runCheck()}
                  >
                    {checking ? "检查中…（最长约 60 秒）" : "运行架构检查"}
                  </button>
                  <span className="system-muted">
                    在服务器上实跑一次架构检查；点击前不会自动执行。
                  </span>
                </div>

                {checkError ? (
                  <div className="system-error">
                    <span>架构检查失败：{checkError}</span>
                  </div>
                ) : null}

                {check ? (
                  <div className="system-check-result">
                    <div className="system-check-line">
                      <span className={"system-status " + (check.ok ? "is-ok" : "is-bad")}>
                        {check.ok ? "通过" : "未通过"}
                      </span>
                      <span className="system-muted">
                        returncode = {check.returncode === null ? "—" : check.returncode}
                        {check.stderr.trim() ? " · 有 stderr" : ""}
                      </span>
                    </div>
                    {checkOutput ? (
                      <pre className="system-pre">{checkOutput}</pre>
                    ) : (
                      <p className="system-muted">（没有输出）</p>
                    )}
                    {checkStderr ? <pre className="system-pre stderr">{checkStderr}</pre> : null}
                  </div>
                ) : null}
              </section>

              {/* ---------- 组件 ---------- */}
              <section className="system-section" aria-label="组件">
                <div className="system-section-head">
                  <h3>组件</h3>
                  <span className="system-section-note">
                    {snapshot.components.length} 个可安装组件
                  </span>
                </div>
                {snapshot.components.length === 0 ? (
                  <p className="system-muted">后端没有返回组件列表。</p>
                ) : (
                  <div className="system-components">
                    {snapshot.components.map((component) => (
                      <ComponentCard key={component.name} component={component} />
                    ))}
                  </div>
                )}
              </section>

              {/* ---------- 契约 ---------- */}
              <section className="system-section" aria-label="契约">
                <div className="system-section-head">
                  <h3>契约</h3>
                  <span className="system-section-note">冻结注册表，改动需同步版本</span>
                </div>
                <div className="system-stats">
                  <StatTile label="冻结流程" value={String(snapshot.frozen.flow_count)} />
                  <StatTile label="冻结事件" value={String(snapshot.frozen.event_count)} />
                  <StatTile
                    label="flow registry"
                    value={snapshot.frozen.flow_registry_version}
                  />
                  <StatTile
                    label="event catalog"
                    value={snapshot.frozen.event_catalog_version}
                  />
                </div>
                <div className="system-contract-block">
                  <span className="system-subhead">允许路由 allowed_routes</span>
                  <div className="system-chips">
                    {snapshot.frozen.allowed_routes.map((route) => (
                      <Chip key={route} mono>
                        {route}
                      </Chip>
                    ))}
                  </div>
                </div>
                <div className="system-contract-block">
                  <span className="system-subhead">投递通道 web_delivery_channels</span>
                  <div className="system-chips">
                    {snapshot.frozen.web_delivery_channels.map((channel) => (
                      <Chip key={channel} mono>
                        {channel}
                      </Chip>
                    ))}
                  </div>
                </div>
                <div className="system-contract-block">
                  <span className="system-subhead">
                    机器可读契约 partner/spec/schemas（{(snapshot.schemas || []).length}）
                  </span>
                  <div className="system-chips">
                    {(snapshot.schemas || []).length === 0 ? (
                      <span className="system-muted">（后端未返回 schema 列表）</span>
                    ) : (
                      (snapshot.schemas || []).map((schema) => (
                        <Chip key={schema.id} mono>
                          {schema.id}
                        </Chip>
                      ))
                    )}
                  </div>
                </div>
              </section>

              {/* ---------- 运行时 ---------- */}
              <section className="system-section" aria-label="运行时">
                <div className="system-section-head">
                  <h3>运行时</h3>
                  <span className="system-section-note">
                    当前进程内的会话与团队 · 打开时实时读取
                  </span>
                </div>
                <div className="system-stats">
                  <StatTile label="会话 sessions" value={String(snapshot.counts.sessions)} />
                  <StatTile label="团队 teams" value={String(snapshot.counts.teams)} />
                  <StatTile label="流程 flows" value={String(snapshot.flows.length)} />
                  <StatTile label="工具 tools" value={String(snapshot.tools.length)} />
                </div>
                <div className="system-contract-block">
                  <span className="system-subhead">工具 tools</span>
                  <div className="system-chips">
                    {snapshot.tools.length === 0 ? (
                      <span className="system-muted">（无）</span>
                    ) : (
                      snapshot.tools.map((tool) => (
                        <Chip key={tool} mono>
                          {tool}
                        </Chip>
                      ))
                    )}
                  </div>
                </div>

                <h4 className="system-subhead">最近团队</h4>
                {teamsError ? (
                  <div className="system-error">
                    <span>团队列表读取失败：{teamsError}</span>
                    <button type="button" className="ghost" onClick={() => void loadTeams()}>
                      重试
                    </button>
                  </div>
                ) : loadingTeams && teams.length === 0 ? (
                  <p className="system-muted">正在读取最近团队…</p>
                ) : teams.length === 0 ? (
                  <p className="system-muted">还没有团队运行记录。</p>
                ) : (
                  <div className="system-teams">
                    {teams.map((team) => (
                      <TeamRow key={team.team_id} team={team} />
                    ))}
                  </div>
                )}
              </section>
              <TaskGraphs />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
