"""chat_responder — 组件协议 v1 样例（kind=llm）。

工厂函数：``build(ctx) -> ChatResponderComponent``。

组件通过 LLM 能力缝 ````partner.llm.seam.build_provider```` 构造真实 provider
（读 workspace 的 api.json 配置），提供：

* ``describe()``：provider / model / base_url **脱敏**信息（base_url 只留
  host:port，绝不暴露 api_key）；
* ``async respond(prompt, max_tokens=512)``：调用一次 provider.chat，返回
  ``{text, model, provider, elapsed_ms}``。

测试通过 monkeypatch ``partner.llm.seam.build_provider`` 注入 fake provider，
不依赖真实网络或模型。
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from partner.llm import seam as llm_seam

COMPONENT_NAME = "chat_responder"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "llm"
COMPONENT_SUMMARY = "LLM 应答组件：按 workspace 配置构造 provider，describe 脱敏、respond 单次对话。"
COMPONENT_EMIT = "component/chat_responder/responded"


def _redact_base_url(base_url: str) -> str:
    """Only expose host[:port] from a provider URL; never path or credentials."""

    if not base_url:
        return ""
    try:
        parts = urlsplit(str(base_url))
    except ValueError:
        return ""
    if not parts.hostname:
        return ""
    host = parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    return host


class ChatResponderComponent:
    """Single-shot chat over the configured OpenAI-compatible provider."""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.workspace = getattr(ctx, "workspace", None)
        self.settings: Dict[str, Any] = dict(getattr(ctx, "settings", None) or {})
        self.started = False
        self.call_count = 0
        self._provider: Optional[Any] = None
        self._build_error: Optional[str] = None
        self._build_attempted = False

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
            "configured": self._provider is not None,
            "calls": self.call_count,
            "error": self._build_error,
        }

    def describe(self) -> Dict[str, Any]:
        """Provider metadata, redacted: host:port only, never the API key."""

        info: Dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "started": self.started,
            "calls": self.call_count,
            "configured": False,
            "provider": "",
            "model": "",
            "base_url": "",
            "error": None,
        }
        provider = self._get_provider()
        if provider is None:
            info["error"] = self._build_error
            return info
        info.update(
            {
                "configured": True,
                "provider": str(getattr(provider, "name", "") or ""),
                "model": str(getattr(provider, "model", "") or ""),
                "base_url": _redact_base_url(getattr(provider, "base_url", "") or ""),
            }
        )
        return info

    # ── llm surface ────────────────────────────────────────────────────
    async def respond(self, prompt: str, max_tokens: int = 512) -> Dict[str, Any]:
        """One chat round-trip; raises the provider error unchanged if it fails."""

        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt 必须是非空字符串")
        provider = self._get_provider()
        if provider is None:
            raise llm_seam.LLMError(
                f"provider 不可用：{self._build_error or '未配置'}",
                code="ERR_LLM_CONFIG",
            )

        started_at = time.monotonic()
        response = await provider.chat(
            [{"role": "user", "content": prompt}],
            max_tokens=int(max_tokens),
        )
        elapsed_ms = int(getattr(response, "elapsed_ms", 0) or 0)
        if elapsed_ms <= 0:
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
        text = str(getattr(response, "content", "") or "")
        payload: Dict[str, Any] = {
            "text": text,
            "model": str(getattr(response, "model", "") or getattr(provider, "model", "")),
            "provider": str(
                getattr(response, "provider", "") or getattr(provider, "name", "")
            ),
            "elapsed_ms": elapsed_ms,
        }
        self.call_count += 1
        self._emit(payload)
        return payload

    # ── internals ──────────────────────────────────────────────────────
    def _get_provider(self) -> Optional[Any]:
        if not self._build_attempted:
            self._build_attempted = True
            provider_name = str(self.settings.get("llm_provider") or "")
            try:
                self._provider = llm_seam.build_provider(
                    str(self.workspace) if self.workspace is not None else "",
                    provider_name,
                )
            except Exception as exc:  # noqa: BLE001 - keep message out of describe()
                # Never store the exception message: it may embed api_key/base_url.
                self._provider = None
                self._build_error = f"provider 构造失败（{type(exc).__name__}）"
        return self._provider

    def _emit(self, payload: Dict[str, Any]) -> None:
        emit = getattr(self.ctx, "emit", None) if self.ctx is not None else None
        if not callable(emit):
            return
        try:
            emit(COMPONENT_EMIT, payload)
        except Exception:  # noqa: BLE001 - emitting must never break a response
            pass


def build(ctx: Optional[Any] = None) -> ChatResponderComponent:
    """Factory used by the component registry (``entrypoint``)."""

    return ChatResponderComponent(ctx)
