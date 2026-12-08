import { useEffect, useState } from "react";
import { api, ConfigView as Config } from "../lib/api";
import { EmptyState, ErrorState } from "../components/EmptyState";

export function ConfigViewPage() {
  const [cfg, setCfg] = useState<Config | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .config()
      .then(setCfg)
      .catch((e) => setErr(e.message));
  }, []);

  if (err) return <ErrorState message={err} />;
  if (!cfg) return <EmptyState message="正在读取配置…" />;

  return (
    <>
      <section className="page-card">
        <div className="card-head">
          <h2>运行时配置</h2>
          <p>当前使用的模型、可用实例，以及预算上限。数据直接来自后端配置文件。</p>
        </div>
        <div className="kv-row">
          <span>当前模型</span>
          <strong>{cfg.model || "未配置"}</strong>
        </div>
        <div className="kv-row">
          <span>执行模式</span>
          <strong>{cfg.mode || "默认"}</strong>
        </div>
      </section>

      <section className="page-card">
        <div className="card-head">
          <h2>可用实例</h2>
          <p>每个实例绑定一个项目与一个 Bot persona，发起任务时按实例路由。</p>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>实例</th>
                <th>项目</th>
                <th>persona</th>
                <th>Bot ID</th>
                <th>Bot 名称</th>
              </tr>
            </thead>
            <tbody>
              {cfg.instances.length === 0 ? (
                <tr>
                  <td colSpan={5}>还没有配置任何实例。</td>
                </tr>
              ) : (
                cfg.instances.map((instance) => (
                  <tr key={instance.instance_id}>
                    <td>{instance.instance_id}</td>
                    <td>{instance.project_id}</td>
                    <td>{instance.persona_hint || "—"}</td>
                    <td>{instance.bot_id}</td>
                    <td>{instance.bot_name}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="page-card">
        <div className="card-head">
          <h2>预算视图</h2>
          <p>后端返回的原始预算配置，展开查看完整字段。</p>
        </div>
        <details className="details">
          <summary>展开预算 JSON</summary>
          <pre className="json-block">{JSON.stringify(cfg.budget ?? {}, null, 2)}</pre>
        </details>
      </section>
    </>
  );
}
