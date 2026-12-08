import { Fragment, useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import type { Artifact, ConfigView, EvolutionRun, Job, Project, WorkResult } from "../lib/api";
import { currentStepLabel, formatBytes, formatElapsed, modeLabel, truncate } from "../lib/labels";
import { useModelCatalog } from "../lib/model";
import { RichText } from "../lib/rich";
import { StatusBadge } from "../components/StatusBadge";
import { TopBar } from "../components/TopBar";
import type { AuthState } from "../components/TopBar";
import { fmtDateTime } from "../components/TimelineList";
import type { Page } from "../lib/views";

interface HealthView {
  ok: boolean;
  workspace?: string;
}

interface SectionErrors {
  meta: string;
  jobs: string;
  artifacts: string;
  projects: string;
  runs: string;
}

const EMPTY_ERRORS: SectionErrors = {
  meta: "",
  jobs: "",
  artifacts: "",
  projects: "",
  runs: "",
};

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function baseName(path: string): string {
  const parts = String(path || "").split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

function jobHeadline(job: Job): string {
  return job.title || job.request || job.job_id;
}

export function Work({
  auth,
  page,
  onNavigate,
}: {
  auth: AuthState;
  page: Page;
  onNavigate: (page: Page) => void;
}) {
  const [health, setHealth] = useState<HealthView | null>(null);
  const [config, setConfig] = useState<ConfigView | null>(null);
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [artifacts, setArtifacts] = useState<Artifact[] | null>(null);
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [runs, setRuns] = useState<EvolutionRun[] | null>(null);
  const [errors, setErrors] = useState<SectionErrors>(EMPTY_ERRORS);
  const [refreshing, setRefreshing] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);

  const [openJob, setOpenJob] = useState("");
  const [results, setResults] = useState<Record<string, WorkResult>>({});
  const [resultErrors, setResultErrors] = useState<Record<string, string>>({});
  const [resultLoading, setResultLoading] = useState("");

  const { models, selected, defaultModel, loading: modelsLoading, error: modelsError, setSelected } =
    useModelCatalog();

  const loadJobs = useCallback(async () => {
    try {
      const result = await api.listJobs({ limit: 50 });
      setJobs(Array.isArray(result.jobs) ? result.jobs : []);
      setErrors((prev) => ({ ...prev, jobs: "" }));
    } catch (err) {
      setErrors((prev) => ({ ...prev, jobs: errText(err) }));
    }
  }, []);

  const loadAll = useCallback(async () => {
    setRefreshing(true);
    const settled = await Promise.allSettled([
      api.healthz(),
      api.config(),
      api.listJobs({ limit: 50 }),
      api.listArtifacts({ limit: 200 }),
      api.listProjects(),
      api.evolutionRuns({ limit: 50 }),
    ]);
    const [healthRes, configRes, jobsRes, artifactsRes, projectsRes, runsRes] = settled;
    const nextErrors: SectionErrors = { ...EMPTY_ERRORS };
    const messages: string[] = [];

    if (healthRes.status === "fulfilled") {
      setHealth(healthRes.value as HealthView);
    } else {
      setHealth(null);
      messages.push("健康检查读取失败：" + errText(healthRes.reason));
    }
    if (configRes.status === "fulfilled") {
      setConfig(configRes.value);
    } else {
      setConfig(null);
      messages.push("配置读取失败：" + errText(configRes.reason));
    }
    nextErrors.meta = messages.join("；");

    if (jobsRes.status === "fulfilled") {
      const value = jobsRes.value;
      setJobs(Array.isArray(value.jobs) ? value.jobs : []);
    } else {
      nextErrors.jobs = errText(jobsRes.reason);
    }
    if (artifactsRes.status === "fulfilled") {
      const value = artifactsRes.value;
      setArtifacts(Array.isArray(value.artifacts) ? value.artifacts : []);
    } else {
      nextErrors.artifacts = errText(artifactsRes.reason);
    }
    if (projectsRes.status === "fulfilled") {
      const value = projectsRes.value;
      setProjects(Array.isArray(value.projects) ? value.projects : []);
    } else {
      nextErrors.projects = errText(projectsRes.reason);
    }
    if (runsRes.status === "fulfilled") {
      const value = runsRes.value;
      setRuns(Array.isArray(value.runs) ? value.runs : []);
    } else {
      nextErrors.runs = errText(runsRes.reason);
    }

    setErrors(nextErrors);
    setUpdatedAt(Date.now());
    setRefreshing(false);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Workbench keeps itself fresh while the tab is visible: a running job's
  // status row is the thing that changes most often, so only /api/jobs is
  // re-fetched on the timer; everything else waits for the manual refresh.
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      void loadJobs();
    }, 5000);
    const onVisible = () => {
      if (document.visibilityState === "visible") void loadJobs();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [loadJobs]);

  const loadResult = useCallback(async (jobId: string) => {
    setResultLoading(jobId);
    try {
      const result = await api.workResult(jobId);
      setResults((prev) => ({ ...prev, [jobId]: result }));
      setResultErrors((prev) => ({ ...prev, [jobId]: "" }));
    } catch (err) {
      setResultErrors((prev) => ({ ...prev, [jobId]: errText(err) }));
    } finally {
      setResultLoading("");
    }
  }, []);

  const toggleJob = useCallback(
    (jobId: string) => {
      if (openJob === jobId) {
        setOpenJob("");
        return;
      }
      setOpenJob(jobId);
      if (!results[jobId]) void loadResult(jobId);
    },
    [loadResult, openJob, results],
  );

  const cancelJob = useCallback(
    async (job: Job) => {
      if (!auth.csrf) return;
      try {
        await api.cancel(job.job_id, auth.csrf);
      } catch (err) {
        setErrors((prev) => ({ ...prev, jobs: errText(err) }));
      }
      await loadJobs();
      if (openJob === job.job_id) await loadResult(job.job_id);
    },
    [auth.csrf, loadJobs, loadResult, openJob],
  );

  const selectedLabel =
    models.find((row) => row.model === selected)?.label || selected || defaultModel || "默认模型";

  return (
    <div className="page-shell">
      <TopBar auth={auth} page={page} onNavigate={onNavigate}>
        <span className="muted">
          {updatedAt ? "最近刷新 " + fmtDateTime(new Date(updatedAt).toISOString()) : "读取中…"}
        </span>
        <button type="button" className="ghost" disabled={refreshing} onClick={() => void loadAll()}>
          {refreshing ? "刷新中…" : "刷新"}
        </button>
      </TopBar>

      <main className="page-main">
        <div className="page-head work-head">
          <div className="work-head-copy">
            <h1>工作台</h1>
            <p>
              所有自动转交的工作、产物、项目和自进化记录都在这一页。对话页里点「工作台 →」也会回到这里。
            </p>
          </div>
          <div className="model-picker work-model-picker">
            <span>默认模型</span>
            <select
              aria-label="默认模型"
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
            <small>
              {modelsError ? "模型列表读取失败：" + modelsError : "对话页默认用这个模型，当前仅默认模型可用。"}
            </small>
          </div>
        </div>

        <div className="manage-page">
          {/* ---------------------------------------------------- 服务状态 */}
          <section className="page-card">
            <div className="card-head manage-head">
              <div>
                <h2>服务状态</h2>
                <p>健康检查、运行配置与可用模型。</p>
              </div>
              <span className={"status-badge status-" + (health ? (health.ok ? "completed" : "failed") : "pending")}>
                {health === null ? "读取中…" : health.ok ? "正常" : "异常"}
              </span>
            </div>
            {errors.meta ? <div className="error-state">{errors.meta}</div> : null}
            <div className="kv-list">
              <div className="kv-row">
                <span>服务</span>
                <strong>{health === null ? "读取中…" : health.ok ? "正常（/healthz ok）" : "异常"}</strong>
              </div>
              <div className="kv-row">
                <span>运行模式</span>
                <strong>{config?.mode || "未知"}</strong>
              </div>
              <div className="kv-row">
                <span>配置默认模型</span>
                <strong className="mono">{config?.model || "未知"}</strong>
              </div>
              <div className="kv-row">
                <span>当前选择</span>
                <strong className="mono">{selectedLabel}</strong>
              </div>
              <div className="kv-row">
                <span>工作区</span>
                <strong className="mono">{config?.workspace || health?.workspace || "未返回"}</strong>
              </div>
              <div className="kv-row">
                <span>实例数</span>
                <strong>{config?.instances?.length ?? 0}</strong>
              </div>
            </div>
            {models.length > 0 ? (
              <div className="service-models">
                <span className="result-section-title">可用模型</span>
                <div className="model-catalog">
                  {models.map((row) => (
                    <span
                      key={row.id}
                      className={
                        "model-catalog-item" + (row.model === defaultModel ? " is-default" : " is-reserve")
                      }
                      title={"provider: " + row.provider}
                    >
                      {row.label || row.model}
                      {row.model === defaultModel ? " · 默认" : " · 预留"}
                    </span>
                  ))}
                </div>
              </div>
            ) : null}
            {config?.instances?.length ? (
              <details className="details">
                <summary>实例列表（{config.instances.length}）</summary>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>实例</th>
                        <th>项目</th>
                        <th>人格</th>
                        <th>Bot</th>
                      </tr>
                    </thead>
                    <tbody>
                      {config.instances.map((instance) => (
                        <tr key={instance.instance_id}>
                          <td className="mono">{instance.instance_id}</td>
                          <td className="mono">{instance.project_id || "—"}</td>
                          <td>{instance.persona_hint || "—"}</td>
                          <td>{instance.bot_name || instance.bot_id || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            ) : null}
          </section>

          {/* ---------------------------------------------------- 最近工作 */}
          <section className="page-card">
            <div className="card-head manage-head">
              <div>
                <h2>最近工作</h2>
                <p>点一行展开该工作的实际报告摘要和产物。列表每 5 秒刷新。</p>
              </div>
              <span className="muted">{jobs ? jobs.length + " 条" : "读取中…"}</span>
            </div>
            {errors.jobs ? <div className="error-state">工作记录读取失败：{errors.jobs}</div> : null}
            {jobs === null && !errors.jobs ? (
              <p className="muted">正在读取工作记录…</p>
            ) : jobs && jobs.length === 0 ? (
              <div className="empty-state">暂无工作。回对话页发一条需要动手的消息，Partner 会自动转成工作。</div>
            ) : null}
            {jobs && jobs.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table job-table">
                  <thead>
                    <tr>
                      <th>状态</th>
                      <th>工作</th>
                      <th>实例</th>
                      <th>模式</th>
                      <th>当前步骤</th>
                      <th>更新</th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.map((job) => {
                      const open = openJob === job.job_id;
                      const result = results[job.job_id];
                      return (
                        <Fragment key={job.job_id}>
                          <tr
                            className={"job-row" + (open ? " open" : "")}
                            onClick={() => toggleJob(job.job_id)}
                            title="点击展开工作详情"
                          >
                            <td>
                              <StatusBadge status={job.status} />
                            </td>
                            <td>
                              <div className="job-time">{fmtDateTime(job.created_at)}</div>
                              <div className="job-title">{truncate(jobHeadline(job), 70)}</div>
                              <code className="job-id">{job.job_id}</code>
                              {job.error ? (
                                <div className="job-error" title={job.error}>
                                  {truncate(job.error, 90)}
                                </div>
                              ) : null}
                            </td>
                            <td className="mono">{job.assigned_instance || job.origin_instance || "—"}</td>
                            <td>{job.mode ? modeLabel(job.mode) : "—"}</td>
                            <td>
                              {job.current_event_id ? (
                                currentStepLabel(job.current_event_id)
                              ) : (
                                <span className="muted">—</span>
                              )}
                            </td>
                            <td>{fmtDateTime(job.updated_at)}</td>
                          </tr>
                          {open ? (
                            <tr className="timeline-row">
                              <td colSpan={6}>
                                <div className="result-panel">
                                  <div className="result-meta">
                                    {job.status === "running" && auth.csrf ? (
                                      <button
                                        type="button"
                                        className="ghost"
                                        onClick={(event) => {
                                          event.stopPropagation();
                                          void cancelJob(job);
                                        }}
                                      >
                                        取消工作
                                      </button>
                                    ) : null}
                                    {resultLoading === job.job_id ? (
                                      <span className="muted">正在读取工作结果…</span>
                                    ) : null}
                                    <button
                                      type="button"
                                      className="ghost"
                                      onClick={(event) => {
                                        event.stopPropagation();
                                        void loadResult(job.job_id);
                                      }}
                                    >
                                      刷新详情
                                    </button>
                                  </div>
                                  {resultErrors[job.job_id] ? (
                                    <div className="error-state">
                                      工作结果读取失败：{resultErrors[job.job_id]}
                                    </div>
                                  ) : null}
                                  {result ? (
                                    <>
                                      <div className="result-meta">
                                        <StatusBadge status={result.status} />
                                        {result.current_event_id ? (
                                          <span className="muted">
                                            当前步骤：{currentStepLabel(result.current_event_id)}
                                          </span>
                                        ) : null}
                                        {typeof result.elapsed_seconds === "number" ? (
                                          <span className="muted">
                                            用时 {formatElapsed(result.elapsed_seconds)}
                                          </span>
                                        ) : null}
                                        <span className="muted">产物 {result.artifacts.length} 个</span>
                                      </div>
                                      {result.request ? (
                                        <div className="result-section">
                                          <div className="result-section-title">请求</div>
                                          <p className="result-request">{result.request}</p>
                                        </div>
                                      ) : null}
                                      {result.error ? (
                                        <div className="error-state">{result.error}</div>
                                      ) : null}
                                      <div className="result-section">
                                        <div className="result-section-title">报告摘要</div>
                                        {result.summary ? (
                                          <div className="result-summary">
                                            <RichText text={result.summary} />
                                          </div>
                                        ) : (
                                          <p className="muted">
                                            {job.status === "running"
                                              ? "工作执行中，摘要会在这里出现。"
                                              : "暂无报告摘要。"}
                                          </p>
                                        )}
                                      </div>
                                      <div className="result-section">
                                        <div className="result-section-title">
                                          产物（{result.artifacts.length}）
                                        </div>
                                        {result.artifacts.length === 0 ? (
                                          <p className="muted">暂无产物。</p>
                                        ) : (
                                          <div className="result-artifacts">
                                            {result.artifacts.map((artifact, index) => (
                                              <a
                                                key={artifact.artifact_id || artifact.name + "-" + index}
                                                className="artifact-download"
                                                href={artifact.download_url}
                                                target="_blank"
                                                rel="noreferrer"
                                              >
                                                ↓ {artifact.name || baseName(artifact.path || "")}
                                                {artifact.size_bytes
                                                  ? " · " + formatBytes(artifact.size_bytes)
                                                  : ""}
                                              </a>
                                            ))}
                                          </div>
                                        )}
                                      </div>
                                    </>
                                  ) : null}
                                </div>
                              </td>
                            </tr>
                          ) : null}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>

          {/* ---------------------------------------------------- 产物 */}
          <section className="page-card">
            <div className="card-head manage-head">
              <div>
                <h2>产物</h2>
                <p>最近 200 个产物，直接下载。</p>
              </div>
              <span className="muted">{artifacts ? artifacts.length + " 个" : "读取中…"}</span>
            </div>
            {errors.artifacts ? <div className="error-state">产物读取失败：{errors.artifacts}</div> : null}
            {artifacts === null && !errors.artifacts ? (
              <p className="muted">正在读取产物…</p>
            ) : artifacts && artifacts.length === 0 ? (
              <div className="empty-state">暂无产物。</div>
            ) : null}
            {artifacts && artifacts.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>名称</th>
                      <th>类型</th>
                      <th>大小</th>
                      <th>产生时间</th>
                      <th>下载</th>
                    </tr>
                  </thead>
                  <tbody>
                    {artifacts.map((item) => (
                      <tr key={item.artifact_id}>
                        <td>
                          <div className="artifact-name">{baseName(item.path)}</div>
                          <div className="artifact-path" title={item.path}>
                            {item.path}
                          </div>
                        </td>
                        <td>
                          <span className="status-badge status-pending">{item.kind || item.type || "产物"}</span>
                        </td>
                        <td className="mono">{formatBytes(item.size_bytes ?? item.byte_size ?? 0)}</td>
                        <td>{fmtDateTime(item.produced_at)}</td>
                        <td>
                          <a
                            className="artifact-download"
                            href={item.download_url}
                            target="_blank"
                            rel="noreferrer"
                          >
                            ↓ 下载
                          </a>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>

          {/* ---------------------------------------------------- 项目 */}
          <section className="page-card">
            <div className="card-head manage-head">
              <div>
                <h2>项目</h2>
                <p>已登记的项目与负责实例。</p>
              </div>
              <span className="muted">{projects ? projects.length + " 个" : "读取中…"}</span>
            </div>
            {errors.projects ? <div className="error-state">项目读取失败：{errors.projects}</div> : null}
            {projects === null && !errors.projects ? (
              <p className="muted">正在读取项目…</p>
            ) : projects && projects.length === 0 ? (
              <div className="empty-state">暂无项目。</div>
            ) : null}
            {projects && projects.length > 0 ? (
              <div className="project-grid">
                {projects.map((project) => (
                  <article className="project-card" key={project.project_id}>
                    <div className="project-card-head">
                      <strong className="mono">{project.project_id}</strong>
                      <StatusBadge status={project.status} />
                    </div>
                    <p>{project.summary || "暂无摘要。"}</p>
                    <div className="muted">负责实例：{project.owner_instance || "—"}</div>
                  </article>
                ))}
              </div>
            ) : null}
          </section>

          {/* ---------------------------------------------------- 自进化 */}
          <section className="page-card">
            <div className="card-head manage-head">
              <div>
                <h2>自进化 runs</h2>
                <p>回归 / 自进化运行记录（最近 50 条）。</p>
              </div>
              <span className="muted">{runs ? runs.length + " 条" : "读取中…"}</span>
            </div>
            {errors.runs ? <div className="error-state">自进化记录读取失败：{errors.runs}</div> : null}
            {runs === null && !errors.runs ? (
              <p className="muted">正在读取自进化记录…</p>
            ) : runs && runs.length === 0 ? (
              <div className="empty-state">暂无自进化记录。</div>
            ) : null}
            {runs && runs.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>Run</th>
                      <th>Protocol</th>
                      <th>模型</th>
                      <th>状态</th>
                      <th>评分 / 问题</th>
                      <th>Fixture</th>
                      <th>Code SHA</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => (
                      <tr key={run.run_id}>
                        <td>{fmtDateTime((run as EvolutionRun & { started_at?: string }).started_at)}</td>
                        <td className="mono">{truncate(run.run_id, 26)}</td>
                        <td className="mono">{run.protocol_id}</td>
                        <td className="mono">{run.model}</td>
                        <td>
                          <StatusBadge status={run.state} />
                        </td>
                        <td className="mono">
                          {run.score_count} / {run.issue_count}
                        </td>
                        <td>{run.fixture || "—"}</td>
                        <td className="mono">
                          {truncate(run.code_sha || "", 12)}
                          {run.code_dirty ? " · dirty" : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>
        </div>
      </main>
    </div>
  );
}
