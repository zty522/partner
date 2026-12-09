// Task-graph section inside the system panel (task graph step 7).
//
// Shows the durable graphs the scheduler writes under
// `<workspace>/state/tasks/<root_job_id>.json`: one row per graph with its
// rollup status, and an expandable task list (kind, status, attempts, error).
// Every fetch failure renders an inline error instead of a blank block.
import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import type { TaskGraphRow, TaskRow } from "../lib/api";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function shortId(value: string): string {
  if (!value) return "—";
  return value.length > 26 ? `${value.slice(0, 12)}…${value.slice(-8)}` : value;
}

function statusLabel(status?: string | null): string {
  switch (status) {
    case "completed":
    case "succeeded":
      return "完成";
    case "failed":
      return "失败";
    case "cancelled":
      return "取消";
    case "running":
      return "进行中";
    case "dispatched":
    case "ready":
      return "待执行";
    case "queued":
    case "pending":
      return "排队";
    case "blocked":
      return "依赖中";
    case "skipped":
      return "跳过";
    default:
      return status || "未知";
  }
}

function statusClass(status?: string | null): string {
  switch (status) {
    case "completed":
    case "succeeded":
      return "is-ok";
    case "failed":
      return "is-bad";
    case "running":
      return "is-busy";
    default:
      return "is-idle";
  }
}

function countsText(row: TaskGraphRow): string {
  const entries = Object.entries(row.by_status || {}).filter(([, value]) => value > 0);
  if (entries.length === 0) return "无任务";
  return entries.map(([key, value]) => `${statusLabel(key)} ${value}`).join(" · ");
}

function TaskRowView({ task }: { task: TaskRow }) {
  const deps = (task.depends_on || []).length > 0 ? task.depends_on.join("，") : "无依赖";
  return (
    <li className="system-task-row">
      <div className="system-task-main">
        <span className={"system-chip " + statusClass(task.status)}>{statusLabel(task.status)}</span>
        <code className="system-task-id">{task.task_id}</code>
        <span className="system-kind">{task.kind}</span>
        {task.attempts > 1 ? <span className="system-muted">尝试 {task.attempts} 次</span> : null}
      </div>
      <div className="system-task-meta">
        <span>依赖：{deps}</span>
        {task.error ? <span className="system-task-error">错误：{task.error}</span> : null}
      </div>
    </li>
  );
}

export function TaskGraphs() {
  const [graphs, setGraphs] = useState<TaskGraphRow[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState("");
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [detailError, setDetailError] = useState("");
  const [loadingDetail, setLoadingDetail] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await api.tasks(20);
      setGraphs(result.graphs);
    } catch (err) {
      setError(errText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = useCallback(
    async (rootJobId: string) => {
      if (expanded === rootJobId) {
        setExpanded("");
        setTasks([]);
        setDetailError("");
        return;
      }
      setExpanded(rootJobId);
      setTasks([]);
      setDetailError("");
      setLoadingDetail(true);
      try {
        const detail = await api.taskGraph(rootJobId);
        setTasks(detail.tasks);
      } catch (err) {
        setDetailError(errText(err));
      } finally {
        setLoadingDetail(false);
      }
    },
    [expanded],
  );

  return (
    <section className="system-section" aria-label="任务图">
      <div className="system-section-head">
        <h3>任务图</h3>
        <button type="button" className="ghost" onClick={() => void load()} disabled={loading}>
          {loading ? "读取中…" : "刷新"}
        </button>
      </div>
      <p className="system-section-note">
        调度器写入的持久任务图（state/tasks）。点开一条看每个任务的状态、依赖和错误。
      </p>
      {error ? (
        <div className="system-error">
          <span>任务图读取失败：{error}</span>
          <button type="button" className="ghost" onClick={() => void load()}>
            重试
          </button>
        </div>
      ) : loading && graphs.length === 0 ? (
        <p className="system-muted">正在读取任务图…</p>
      ) : graphs.length === 0 ? (
        <p className="system-muted">还没有任务图记录。</p>
      ) : (
        <div className="system-task-graphs">
          {graphs.map((row) => (
            <div className="system-task-graph" key={row.root_job_id || row.graph_id}>
              <button
                type="button"
                className="system-task-graph-head"
                onClick={() => void toggle(row.root_job_id)}
                aria-expanded={expanded === row.root_job_id}
              >
                <span className={"system-chip " + statusClass(row.rollup)}>
                  {statusLabel(row.rollup)}
                </span>
                <code className="system-task-graph-id">{shortId(row.root_job_id)}</code>
                <span className="system-muted">{countsText(row)}</span>
                <span className="system-task-caret">{expanded === row.root_job_id ? "▾" : "▸"}</span>
              </button>
              {expanded === row.root_job_id ? (
                <div className="system-task-detail">
                  {loadingDetail ? (
                    <p className="system-muted">正在读取任务…</p>
                  ) : detailError ? (
                    <div className="system-error">
                      <span>任务读取失败：{detailError}</span>
                    </div>
                  ) : tasks.length === 0 ? (
                    <p className="system-muted">该任务图没有任务记录。</p>
                  ) : (
                    <ul className="system-task-list">
                      {tasks.map((task) => (
                        <TaskRowView key={task.task_id} task={task} />
                      ))}
                    </ul>
                  )}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
