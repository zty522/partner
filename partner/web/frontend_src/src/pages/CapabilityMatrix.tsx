import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { EmptyState, ErrorState } from "../components/EmptyState";

export function CapabilityMatrix() {
  const [info, setInfo] = useState<{ path: string; size_bytes: number } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .capabilityMatrix()
      .then(setInfo)
      .catch((e) => setErr(e.message));
  }, []);

  if (err) return <ErrorState message={err} />;
  if (!info) return <EmptyState message="正在读取能力矩阵…" />;

  const href = /^https?:\/\//.test(info.path) ? info.path : undefined;

  return (
    <section className="page-card">
      <div className="card-head">
        <h2>能力矩阵</h2>
        <p>记录每个实例当前的 persona、工具与能力覆盖情况，方便判断任务该派给谁。</p>
      </div>
      <div className="kv-row">
        <span>文档路径</span>
        <strong><code>{info.path}</code></strong>
      </div>
      <div className="kv-row">
        <span>文档大小</span>
        <strong>{info.size_bytes} 字节</strong>
      </div>
      <div className="kv-row">
        <span>查看方式</span>
        <strong>
          {href ? (
            <a href={href} target="_blank" rel="noreferrer">
              在新窗口打开
            </a>
          ) : (
            "该文档保存在服务器工作区，可直接查看源文件"
          )}
        </strong>
      </div>
    </section>
  );
}
