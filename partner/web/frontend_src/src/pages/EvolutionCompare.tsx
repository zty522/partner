import { useEffect, useState } from "react";
import { api, EvolutionRun } from "../lib/api";
import { EmptyState, ErrorState } from "../components/EmptyState";

export function EvolutionCompare() {
  const [runs, setRuns] = useState<EvolutionRun[] | null>(null);
  const [selected, setSelected] = useState<EvolutionRun | null>(null);
  const [comparison, setComparison] = useState<unknown | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .evolutionRuns({ limit: 50 })
      .then((r) => setRuns(r.runs))
      .catch((e) => setErr(e.message));
  }, []);

  useEffect(() => {
    if (!selected) return;
    setComparison(null);
    api
      .evolutionCompare(selected.run_id)
      .then((r) => setComparison(r.comparison))
      .catch((e) => setErr(e.message));
  }, [selected]);

  if (err) return <ErrorState message={`无法读取自进化运行：${err}`} />;
  if (runs === null) return <EmptyState message="正在读取自进化运行…" />;

  return (
    <>
      <section className="page-card">
        <div className="card-head">
          <h2>自进化实验运行</h2>
          <p>选择一次运行，查看它的候选版本比较结果。共 {runs.length} 条记录。</p>
        </div>
        {runs.length === 0 ? (
          <EmptyState message="还没有自进化运行记录" />
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>运行 ID</th>
                  <th>协议</th>
                  <th>状态</th>
                  <th>评分</th>
                  <th>问题</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.run_id}>
                    <td>{run.run_id}</td>
                    <td>{run.protocol_id}</td>
                    <td>
                      <span className={`status-badge status-${run.state || "pending"}`}>{run.state || "未知"}</span>
                    </td>
                    <td>{run.score_count ?? 0}</td>
                    <td>{run.issue_count ?? 0}</td>
                    <td>
                      <button
                        type="button"
                        className={"ghost" + (selected?.run_id === run.run_id ? " active" : "")}
                        onClick={() => setSelected(run)}
                      >
                        查看比较
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selected && (
        <section className="page-card">
          <div className="card-head">
            <h2>比较结果：{selected.run_id}</h2>
            <p>候选版本之间的分数与问题对比，原始结构由后端直接返回。</p>
          </div>
          {comparison === null ? (
            <EmptyState message="正在读取比较数据…" />
          ) : (
            <pre className="json-block">{JSON.stringify(comparison, null, 2)}</pre>
          )}
        </section>
      )}
    </>
  );
}
