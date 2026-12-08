"""demo_echo — 组件协议 v1 的最小可运行示例（kind=tool）。

工厂函数：``build(ctx) -> DemoEchoComponent``。
组件只依赖 ``ctx`` 与自身状态；``execute(arguments)`` 把 ``arguments["text"]``
原样返回，用来演示 manifest → build → start → execute 的完整链路。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

COMPONENT_NAME = "demo_echo"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "tool"
COMPONENT_SUMMARY = "示例工具组件：把输入文本原样回显，用于演示组件协议。"


class DemoEchoComponent:
    """回显组件：所有方法都是同步方法（协议同样支持 async）。"""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    # 注册表会在 build 之后注入真正的 ComponentManifest。
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self.call_count = 0

    # ── protocol lifecycle ─────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "started": self.started,
            "calls": self.call_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "started": self.started,
            "calls": self.call_count,
        }

    # ── tool surface ───────────────────────────────────────────────────
    def execute(self, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        """Return ``{"text": arguments["text"]}`` unchanged.

        Raises ``ValueError`` on a missing/non-string ``text`` so callers get a
        structured error instead of a silent empty answer.
        """

        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object with a 'text' field")
        if "text" not in arguments:
            raise ValueError("missing required field: text")
        text = arguments["text"]
        if not isinstance(text, str):
            raise ValueError("field 'text' must be a string")
        self.call_count += 1
        return {"text": text}


def build(ctx: Optional[Any] = None) -> DemoEchoComponent:
    """Factory used by the component registry (``entrypoint``)."""

    return DemoEchoComponent(ctx)
