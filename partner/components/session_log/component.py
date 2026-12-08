"""session_log — 会话日志能力组件（kind=storage）。

包装 ``partner.session``：append-only 会话事件 + 纯函数投影。
自进化可以通过 ``describe()`` 发现「会话日志能做什么」，再用组件方法读取
（``events``/``bubbles``）或追加（``append``）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "session_log"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "storage"
COMPONENT_SUMMARY = "会话日志能力组件：创建/追加/读取 append-only 会话事件，并暴露聊天气泡投影。"


class SessionLogComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self.append_count = 0

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "workspace": str(self._root()),
            "appends": self.append_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["session:log@1"],
            "api": ["create", "append", "events", "bubbles", "list_sessions"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def _root(self) -> Path:
        if self.ctx is not None:
            return Path(self.ctx.workspace)
        return Path.cwd()

    def create(self, title: str = "", model: str = "") -> Dict[str, Any]:
        from partner.session.log import SessionLog

        log = SessionLog.create(self._root(), title=str(title), model=str(model))
        header = dict(getattr(log, "header", {}) or {})
        return {"session_id": header.get("session_id", ""), "title": str(title)}

    def append(self, session_id: str, type: str, data: Dict[str, Any],
               *, actor: str = "component", turn_id: Optional[str] = None) -> Dict[str, Any]:
        from partner.session.log import SessionLog

        log = SessionLog.open(self._root(), str(session_id))
        seq = log.append(str(type), dict(data or {}), actor=str(actor), turn_id=turn_id)
        self.append_count += 1
        return {"session_id": session_id, "seq": seq}

    def events(self, session_id: str, *, from_seq: int = 1, limit: Optional[int] = None) -> Dict[str, Any]:
        from partner.session.log import SessionLog

        log = SessionLog.open(self._root(), str(session_id))
        items = list(log.events(from_seq=int(from_seq), limit=limit) or [])
        return {"events": items, "count": len(items)}

    def bubbles(self, session_id: str) -> Dict[str, Any]:
        from partner.session.log import SessionLog
        from partner.session.projection import chat_bubbles, session_summary

        log = SessionLog.open(self._root(), str(session_id))
        events = list(log.events() or [])
        return {"bubbles": chat_bubbles(events), "summary": session_summary(events)}

    def list_sessions(self, limit: int = 20) -> Dict[str, Any]:
        from partner.session.log import SessionLog

        rows = list(SessionLog.list_sessions(self._root()) or [])
        return {"sessions": rows[: max(1, int(limit))], "count": len(rows)}


def build(ctx: Optional[Any] = None) -> SessionLogComponent:
    return SessionLogComponent(ctx)
