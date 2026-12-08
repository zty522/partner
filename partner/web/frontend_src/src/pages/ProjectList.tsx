import { useEffect, useState } from "react";
import { api, Project } from "../lib/api";
import { EmptyState, ErrorState } from "../components/EmptyState";

export function ProjectList() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .listProjects()
      .then((r) => setProjects(r.projects))
      .catch((e) => setErr(e.message));
  }, []);

  if (err) return <ErrorState message={`无法读取项目列表：${err}`} />;
  if (projects === null) return <EmptyState message="正在读取项目…" />;
  if (projects.length === 0) return <EmptyState message="还没有处于 active 状态的项目" />;

  return (
    <section className="page-card">
      <div className="card-head">
        <h2>项目列表</h2>
        <p>共 {projects.length} 个 active 项目。每个项目由固定实例负责推进。</p>
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>项目 ID</th>
              <th>状态</th>
              <th>负责实例</th>
              <th>简介</th>
            </tr>
          </thead>
          <tbody>
            {projects.map((project) => (
              <tr key={project.project_id}>
                <td>{project.project_id}</td>
                <td>{project.status}</td>
                <td>{project.owner_instance || "—"}</td>
                <td>{project.summary || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
