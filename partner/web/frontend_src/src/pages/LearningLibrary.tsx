import { useEffect, useState } from "react";
import { api, ExternalSource } from "../lib/api";
import { EmptyState, ErrorState } from "../components/EmptyState";

export function LearningLibrary() {
  const [items, setItems] = useState<ExternalSource[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .externalSources()
      .then((r) => setItems(r.sources))
      .catch((e) => setErr(e.message));
  }, []);

  if (err) return <ErrorState message={`无法读取学习来源：${err}`} />;
  if (items === null) return <EmptyState message="正在读取学习来源…" />;
  if (items.length === 0) return <EmptyState message="还没有登记的学习来源" />;

  return (
    <section className="page-card">
      <div className="card-head">
        <h2>学习库</h2>
        <p>已经登记并允许学习的外部来源，共 {items.length} 条。版本、许可和启用状态都需要登记在案。</p>
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>标题</th>
              <th>链接</th>
              <th>版本</th>
              <th>许可</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {items.map((source) => (
              <tr key={source.id}>
                <td>{source.id}</td>
                <td>{source.title}</td>
                <td>
                  <a href={source.url} target="_blank" rel="noreferrer">
                    {source.url}
                  </a>
                </td>
                <td>{source.version_reference || "—"}</td>
                <td>{source.licence || "—"}</td>
                <td>{source.status || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
