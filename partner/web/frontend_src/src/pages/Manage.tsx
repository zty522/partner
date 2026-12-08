import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { Artifact, ConfigView, Job, JobTimeline, Project } from "../lib/api";
import {
  currentStepLabel,
  formatBytes,
  jobStatusLabel,
  modeLabel,
  truncate,
} from "../lib/labels";
import { TimelineList, fmtDateTime } from "../components/TimelineList";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function StatusBadge({ status }: { status: string }) {
  return (
    <span className={"status-badge status-" + (status || "pending")}>{jobStatusLabel(status)}</span>
  );
}

function baseName(path: string): string {
  const value = String(path || "");
  const parts = value.split(/[\\/]/);
  return parts[parts.length - 1] || value;
}

// Single scrolling administration page: service status, recent jobs,
// artifacts and projects, in that order.  No tabs, no extra routes.
export function Manage() {
  const mounted = useRef(true);
  const [health, setHealth] = useState<{ ok: boolean; workspace?: string } | null>(null);
  const [config, setConfig] = useState<ConfigView | null>(null);
  const [metaError, setMetaError] = useState("");
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [jobsError, setJobsError] = useState("");
  const [artifacts, setArtifacts] = useState<Artifact[] | null>(null);
  const [artifactsError, setArtifactsError] = useState("");
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [projectsError, setProjectsError] = useState("");
  const [openJob, setOpenJob] = useState("");
  const [timelines, setTimelines] = useState<Record<string, JobTimeline>>({});
  const [timelineLoading, setTimelineLoading] = useState<Record<string, boolean>>({});
  const [timelineError, setTimelineError] = useState<Record<string, string>>({});
  const [refreshing, setRefreshing] = useState(false);

  const loadMeta = useCallback(async () => {
    try {
      const [hz, cfg] = await Promise.all([api.healthz(), api.config()]);
      if (!mounted.current) return;
      setHealth(hz);
      setConfig(cfg);
      setMetaError("");
    } catch (err) {
      if (!mounted.current) return;
      setMetaError(errText(err));
    }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      const result = await api.listJobs({ limit: 20 });
      if (!mounted.current) return;
      setJobs(Array.isArray(result.jobs) ? result.jobs : []);
      setJobsError("");
    } catch (err) {
      if (!mounted.current) return;
      setJobs([]);
      setJobsError(errText(err));
    }
  }, []);

  const loadArtifacts = useCallback(async () => {
    try {
      const result = await api.listArtifacts({ limit: 50 });
      if (!mounted.current) return;
      setArtifacts(Array.isArray(result.artifacts) ? result.artifacts : []);
      setArtifactsError("");
    } catch (err) {
      if (!mounted.current) return;
      setArtifacts([]);
      setArtifactsError(errText(err));
    }
  }, []);

  const loadProjects = useCallback(async () => {
    try {
      const result = await api.listProjects();
      if (!mounted.current) return;
      setProjects(Array.isArray(result.projects) ? result.projects : []);
      setProjectsError("");
    } catch (err) {
      if (!mounted.current) return;
      setProjects([]);
      setProjectsError(errText(err));
    }
  }, []);

  const loadAll = useCallback(async () => {
    setRefreshing(true);
    await Promise.all([loadMeta(), loadJobs(), loadArtifacts(), loadProjects()]);
    if (mounted.current) setRefreshing(false);
  }, [loadArtifacts, loadJobs, loadMeta, loadProjects]);

  useEffect(() => {
    mounted.current = true;
    void loadAll();
    return () => {
      mounted.current = false;
    };
  }, [loadAll]);

  const loadTimeline = useCallback(async (jobId: string) => {
    setTimelineLoading((prev) => ({ ...prev, [jobId]: true }));
    try {
      const result = await api.jobTimeline(jobId);
      if (!mounted.current) return;
      setTimelines((prev) => ({ ...prev, [jobId]: result }));
      setTimelineError((prev) => ({ ...prev, [jobId]: "" }));
    } catch (err) {
      if (!mounted.current) return;
      setTimelineError((prev) => ({ ...prev, [jobId]: errText(err) }));
    } finally {
      if (mounted.current) setTimelineLoading((prev) => ({ ...prev, [jobId]: false }));
    }
  }, []);

  const toggleJob = useCallback(
    (jobId: string) => {
      setOpenJob((prev) => (prev === jobId ? "" : jobId));
      if (!timelines[jobId]) void loadTimeline(jobId);
    },
    [loadTimeline, timelines],
  );

  return (
    <div className="manage-page">
      {/* ---------------------------------------------------- 服务状态 */}
      <section className="page-card">
        <div className="card-head manage-head">
          <div>
            <h2>服务状态</h2>
            <p>健康检查与当前运行配置。</p>
          </div>
          <button type="button" className="ghost" disabled={refreshing} onClick={() => void loadAll()}>
            {refreshing ? "刷新中…" : "刷新"}
          </button>
        </div>
        {metaError ? (
          <div className="error-state">服务状态读取失败：{metaError}</div>
        ) : (
          <div className="kv-list">
            <div className="kv-row">
              <span>健康检查</span>
              <strong>
                {health === null ? "读取中…" : health.ok ? "正常（ok）" : "异常"}
              </strong>
            </div>
            <div className="kv-row">
              <span>模型</span>
              <strong>{config?.model || "未知"}</strong>
            </div>
            <div className="kv-row">
              <span>模式</span>
              <strong>{config?.mode || "未知"}</strong>
            </div>
            <div className="kv-row">
              <span>工作区</span>
              <strong className="mono">{health?.workspace || "未返回"}</strong>
            </div>
            <div className="kv-row">
              <span>实例数</span>
              <strong>{config?.instances?.length ?? 0}</strong>
            </div>
          </div>
        )}
      </section>

      {/* ---------------------------------------------------- 最近工作 */}
      <section className="page-card">
        <div className="card-head manage-head">
          <div>
            <h2>最近工作</h2>
            <p>最近 20 条工作记录，点击一行展开步骤时间线。</p>
          </div>
          <span className="muted">{jobs ? `${jobs.length} 条` : "读取中…"}</span>
        </div>
        {jobsError ? (
          <div className="error-state">工作记录读取失败：{jobsError}</div>
        ) : jobs === null ? (
          <p className="muted">正在读取工作记录…</p>
        ) : jobs.length === 0 ? (
          <div className="empty-state">还没有工作记录。回到对话页切到「工作」发一条试试。</div>
        ) : (
          <div className="table-wrap">
            <table className="data-table job-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>模式</th>
                  <th>状态</th>
                  <th>当前步骤</th>
                  <th>错误摘要</th>
                </tr>
              </thead>
              <tbody>
                {jobs.map((job) => {
                  const open = openJob === job.job_id;
                  const step = currentStepLabel(job.current_event_id);
                  return (
                    <Fragment key={job.job_id}>
                      <tr
                        className={"job-row" + (open ? " open" : "")}
                        onClick={() => toggleJob(job.job_id)}
                        title={open ? "点击收起步骤" : "点击展开步骤时间线"}
                      >
                        <td>
                          <div className="job-time">
                            <span>{fmtDateTime(job.created_at || job.updated_at)}</span>
                            <code className="job-id">{job.job_id}</code>
                          </div>
                        </td>
                        <td>{modeLabel(job.mode)}</td>
                        <td>
                          <StatusBadge status={job.status} />
                        </td>
                        <td>{step || <span className="muted">—</span>}</td>
                        <td>
                          {job.error ? (
                            <span className="job-error" title={job.error}>
                              {truncate(job.error, 48)}
                            </span>
                          ) : (
                            <span className="muted">—</span>
                          )}
                        </td>
                      </tr>
                      {open && (
                        <tr className="timeline-row">
                          <td colSpan={5}>
                            {timelineLoading[job.job_id] ? (
                              <p className="muted">正在读取步骤…</p>
                            ) : timelineError[job.job_id] ? (
                              <div className="error-state">步骤读取失败：{timelineError[job.job_id]}</div>
                            ) : (
                              <TimelineList
                                events={
                                  timelines[job.job_id]?.history ||
                                  timelines[job.job_id]?.events ||
                                  []
                                }
                              />
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* ---------------------------------------------------- 产物 */}
      <section className="page-card">
        <div className="card-head manage-head">
          <div>
            <h2>产物</h2>
            <p>最近 50 个产物文件，可直接下载。</p>
          </div>
          <span className="muted">{artifacts ? `${artifacts.length} 个` : "读取中…"}</span>
        </div>
        {artifactsError ? (
          <div className="error-state">产物读取失败：{artifactsError}</div>
        ) : artifacts === null ? (
          <p className="muted">正在读取产物…</p>
        ) : artifacts.length === 0 ? (
          <div className="empty-state">还没有产物。</div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>类型</th>
                  <th>文件</th>
                  <th>大小</th>
                  <th>时间</th>
                  <th>下载</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((item) => (
                  <tr key={item.artifact_id}>
                    <td>
                      <span className="status-badge status-pending">{item.kind || item.type || "产物"}</span>
                    </td>
                    <td>
                      <div className="artifact-name">{baseName(item.path)}</div>
                      <div className="artifact-path" title={item.path}>
                        {item.path}
                      </div>
                    </td>
                    <td>{formatBytes(item.byte_size ?? item.size_bytes)}</td>
                    <td>{fmtDateTime(item.created_at ?? item.produced_at)}</td>
                    <td>
                      {item.download_url ? (
                        <a className="link-btn" href={item.download_url} target="_blank" rel="noreferrer">
                          下载
                        </a>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* ---------------------------------------------------- 项目 */}
      <section className="page-card">
        <div className="card-head manage-head">
          <div>
            <h2>项目</h2>
            <p>服务当前登记的项目。</p>
          </div>
          <span className="muted">{projects ? `${projects.length} 个` : "读取中…"}</span>
        </div>
        {projectsError ? (
          <div className="error-state">项目读取失败：{projectsError}</div>
        ) : projects === null ? (
          <p className="muted">正在读取项目…</p>
        ) : projects.length === 0 ? (
          <div className="empty-state">还没有登记项目。</div>
        ) : (
          <div className="project-grid">
            {projects.map((project) => (
              <article className="project-card" key={project.project_id}>
                <div className="project-card-head">
                  <strong>{project.project_id}</strong>
                  <span className={"status-badge status-" + (project.status || "pending")}>
                    {project.status || "未知"}
                  </span>
                </div>
                <p>{project.summary || "暂无项目摘要。"}</p>
                <small>
                  负责人实例：{project.owner_instance || "未分配"}
                </small>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
