"""llm_provider — LLM 能力组件（kind=llm）。

把 ``partner.llm.seam``（OpenAI 兼容 seam）包装成组件协议 v1 的能力组件：
manifest 声明 ``provides.llm``，``configure()`` 解析 workspace 的 api.json，
``chat()`` 执行一次对话（含 tool calls）。组件不缓存密钥、不在日志里输出
api_key；``health()`` 只暴露 provider/model 名称。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "llm_provider"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "llm"
COMPONENT_SUMMARY = "LLM 能力组件：读取 workspace 的 api.json 解析 OpenAI 兼容端点，对外提供 chat 调用与工具调用。"


class LLMProviderComponent:
    """Thin, replaceable capability component around the LLM seam."""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self._provider: Any = None
        self._info: Dict[str, Any] = {}

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        self._provider = None
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "configured": self._provider is not None,
            "provider": self._info.get("name", ""),
            "model": self._info.get("model", ""),
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["llm:openai-compat@1"],
            "api": ["configure", "chat"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def configure(self, workspace: str = "", provider: str = "", model: str = "") -> Dict[str, Any]:
        """Resolve and cache an OpenAI-compatible provider from ``api.json``."""

        from partner.llm.seam import build_provider

        ws = workspace or (str(self.ctx.workspace) if self.ctx is not None else "")
        prov = build_provider(ws, provider, model=model)
        self._provider = prov
        self._info = {
            "name": getattr(prov, "name", provider),
            "model": getattr(prov, "model", model),
        }
        return dict(self._info)

    def chat(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        model: str = "",
        max_tokens: int = 2048,
        temperature: float = 0.0,
    ) -> Dict[str, Any]:
        """Run one chat completion and return a plain dict result."""

        if self._provider is None:
            self.configure()
        provider = self._provider

        async def _run() -> Any:
            return await provider.chat(
                messages,
                tools=tools,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
            )

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            response = asyncio.run(_run())
        else:  # pragma: no cover - we are called from sync component hooks
            response = asyncio.get_event_loop().run_until_complete(_run())

        return {
            "content": getattr(response, "content", ""),
            "model": getattr(response, "model", self._info.get("model", "")),
            "provider": getattr(response, "provider", self._info.get("name", "")),
            "tool_calls": [
                {"call_id": c.call_id, "name": c.name, "arguments": c.arguments}
                for c in (getattr(response, "tool_calls", []) or [])
            ],
            "usage": getattr(response, "usage", {}) or {},
            "elapsed_ms": getattr(response, "elapsed_ms", 0),
        }


def build(ctx: Optional[Any] = None) -> LLMProviderComponent:
    """Component factory referenced by ``manifest.json``."""

    return LLMProviderComponent(ctx)
