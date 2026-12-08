"""storage_index — 存储能力组件（kind=storage）。

把 ``partner.index`` 的只读查询面（job 列表、按 job 查产物）包装成组件协议 v1：
kernel 侧已经通过 storage façade 访问索引层，这个组件提供的是**注册表可发现**
的能力视图，供自进化/诊断工具读取「当前能查什么、怎么查」。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "storage_index"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "storage"
COMPONENT_SUMMARY = "存储能力组件：把 SQLite 索引层的 job/产物查询包装成只读组件接口，供 kernel 与自进化按需查询。"


class StorageIndexComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self.query_count = 0

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> Dict[str, Any]:
        root = self._root()
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "workspace": str(root),
            "queries": self.query_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["storage:indexed@1"],
            "api": ["jobs", "artifacts", "health"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def _root(self) -> Path:
        if self.ctx is not None:
            return Path(self.ctx.workspace)
        return Path.cwd()

    def jobs(self, limit: int = 20) -> Dict[str, Any]:
        """Return recent job records from the indexed store (read-only)."""

        from partner.index.resource_catalog import job_records

        self.query_count += 1
        rows = list(job_records(str(self._root()), limit=max(1, int(limit))) or [])
        return {"jobs": rows[: max(1, int(limit))], "count": len(rows)}

    def artifacts(self, job_id: str) -> Dict[str, Any]:
        """Return artifacts registered for one job."""

        from partner.index.artifact_repository import init as _init

        self.query_count += 1
        repo = _init(str(self._root()))
        rows: List[Dict[str, Any]] = []
        for row in repo.by_job(str(job_id)) or []:
            rows.append(dict(row) if not isinstance(row, dict) else row)
        return {"artifacts": rows, "count": len(rows)}


def build(ctx: Optional[Any] = None) -> StorageIndexComponent:
    return StorageIndexComponent(ctx)
