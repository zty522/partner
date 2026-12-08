"""fs_toolset — 组件协议 v1 样例：把内置只读文件工具包装成真实能力。

工厂函数：``build(ctx) -> FsToolsetComponent``。

组件通过能力缝（``WorkspaceFS`` + ``NullShell``）构造
``partner.tools.builtin.builtin_tools`` 的工具实例：

* ``list_tools()`` 暴露 descriptor 的 name/description 等字段；
* ``execute(name, arguments)`` 只执行 read 类工具（``fs_read`` / ``fs_list``），
  写类 / 执行类 / 网络类工具直接拒绝并说明原因——写入必须走正常的工具流水线
  与审批，不能由组件绕过。

组件只通过 ``ctx`` 访问工作区；不读环境变量、不直接操作 ``subprocess``。
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.fs.seam import WorkspaceFS
from partner.shell.seam import NullShell
from partner.tools.builtin import builtin_tools
from partner.tools.pipeline import ToolCall, validate_arguments

COMPONENT_NAME = "fs_toolset"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "tool"
COMPONENT_SUMMARY = "只读文件工具集组件：用 WorkspaceFS/NullShell 构造 fs_read/fs_list，写类工具一律拒绝。"
COMPONENT_EMIT = "component/fs_toolset/executed"

#: The only tools this component is allowed to execute.  Everything else is
#: rejected even if the underlying descriptor exists in ``builtin_tools``.
READ_ONLY_TOOL_NAMES = ("fs_list", "fs_read")


class FsToolsetComponent:
    """Read-only wrapper around ``partner.tools.builtin`` for one workspace."""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    # The registry injects the real ComponentManifest after build().
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.workspace = Path(getattr(ctx, "workspace", Path.cwd()))
        self.started = False
        self.call_count = 0
        self.denied_count = 0
        # Inject the seams explicitly: NullShell guarantees the wrapped
        # ShellExecTool can never run a command even if it were mis-called.
        self._tools: Dict[str, Any] = {
            tool.descriptor.name: tool
            for tool in builtin_tools(
                self.workspace,
                fs=WorkspaceFS(self.workspace),
                shell=NullShell(self.workspace),
            )
        }

    # ── protocol lifecycle ─────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name, "tools": len(self._tools)}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "started": self.started,
            "tools": len(self._tools),
            "calls": self.call_count,
            "denied": self.denied_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "started": self.started,
            "workspace": str(self.workspace),
            "tool_names": sorted(self._tools),
            "read_only_tools": list(READ_ONLY_TOOL_NAMES),
            "calls": self.call_count,
            "denied": self.denied_count,
        }

    # ── tool surface ───────────────────────────────────────────────────
    def list_tools(self) -> List[Dict[str, Any]]:
        """Return the descriptor name/description of every wrapped tool."""

        rows: List[Dict[str, Any]] = []
        for name in sorted(self._tools):
            descriptor = self._tools[name].descriptor
            rows.append(
                {
                    "name": descriptor.name,
                    "description": descriptor.description,
                    "side_effects": descriptor.side_effects,
                    "requires_approval": bool(descriptor.requires_approval),
                    "allowed": name in READ_ONLY_TOOL_NAMES,
                }
            )
        return rows

    def execute(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute one read-only tool; never raises for user-level denials.

        Returns ``{ok, tool, call_id, text, meta, error}``; refusals carry a
        human-readable ``error``/``reason`` and ``meta.denied == True``.
        """

        if not isinstance(name, str) or not name:
            return self._reject("<invalid>", "工具名必须是非空字符串")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._reject(name, "arguments 必须是对象（dict）")

        tool = self._tools.get(name)
        if tool is None:
            return self._reject(
                name,
                f"未知工具：{name}；本组件提供 {', '.join(sorted(self._tools))}",
            )
        if name not in READ_ONLY_TOOL_NAMES:
            return self._reject(
                name,
                (
                    f"fs_toolset 只允许只读工具 {', '.join(READ_ONLY_TOOL_NAMES)}；"
                    f"拒绝 {name}（side_effects={tool.descriptor.side_effects}）。"
                    "写类/执行类/网络类工具必须走正常的工具流水线与审批。"
                ),
            )

        errors = validate_arguments(dict(arguments), tool.descriptor.inputs)
        if errors:
            return self._reject(name, "参数不合法：" + "; ".join(str(item) for item in errors))

        call = ToolCall(
            call_id=f"fs-toolset-{uuid.uuid4().hex[:8]}",
            name=name,
            arguments=dict(arguments),
        )
        try:
            result = self._run_tool(tool, call)
        except Exception as exc:  # noqa: BLE001 - surface as structured refusal
            return self._reject(name, f"工具执行失败：{type(exc).__name__}: {exc}")

        text = ""
        for item in getattr(result, "content", None) or []:
            if isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text") or "")
                break

        self.call_count += 1
        payload: Dict[str, Any] = {
            "ok": bool(getattr(result, "ok", False)),
            "tool": name,
            "call_id": call.call_id,
            "text": text,
            "meta": dict(getattr(result, "meta", None) or {}),
            "error": getattr(result, "error", None),
        }
        self._emit(payload)
        return payload

    # ── internals ──────────────────────────────────────────────────────
    @staticmethod
    def _run_tool(tool: Any, call: ToolCall) -> Any:
        """Run a builtin tool synchronously (they expose a sync ``run``)."""

        runner = getattr(tool, "run", None)
        if callable(runner):
            return runner(call)
        execute = getattr(tool, "execute", None)
        if callable(execute):
            return asyncio.run(execute(call, {}))
        raise TypeError(f"tool has no runnable body: {call.name}")

    def _reject(self, name: str, reason: str) -> Dict[str, Any]:
        self.denied_count += 1
        payload: Dict[str, Any] = {
            "ok": False,
            "tool": name,
            "call_id": None,
            "text": "",
            "meta": {"denied": True},
            "error": reason,
            "reason": reason,
        }
        self._emit(payload)
        return payload

    def _emit(self, payload: Dict[str, Any]) -> None:
        emit = getattr(self.ctx, "emit", None) if self.ctx is not None else None
        if not callable(emit):
            return
        try:
            emit(COMPONENT_EMIT, payload)
        except Exception:  # noqa: BLE001 - emitting must never break a call
            pass


def build(ctx: Optional[Any] = None) -> FsToolsetComponent:
    """Factory used by the component registry (``entrypoint``)."""

    return FsToolsetComponent(ctx)
