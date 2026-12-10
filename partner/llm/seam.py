"""LLM 能力缝（seam）：模型提供方的可替换接口。

本模块是 partner 智能体基础架构的一部分（2026-12-08 组件化改造）：

1. 统一的消息式调用（``messages`` 列表），而不是单 prompt 字符串；
2. 统一的工具调用请求（OpenAI function-calling 形状），供 ``partner.agent.loop`` 使用；
3. 通过 ``partner.adapters.direct_api`` 的配置解析（``_resolve_api_json``）复用
   ``~/partner_workspace/config/api.json`` 里的 provider 凭据，**不重复实现配置读取**。

只依赖 ``requests``（项目已有依赖）。HTTP 传输可以在测试里注入 fake transport。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, runtime_checkable

from partner.kernel.errors import LLMError as _KernelLLMError


class LLMError(_KernelLLMError):
    """模型调用失败。``code`` 用于上层决定是否重试。"""

    def __init__(self, message: str, *, code: str = "ERR_LLM", status: int = 0, retriable: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retriable = retriable


@dataclass(frozen=True)
class ToolCallRequest:
    """模型请求执行一次工具调用。"""

    call_id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResponse:
    content: str
    tool_calls: List[ToolCallRequest] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    elapsed_ms: int = 0
    finish_reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class LLMProvider(Protocol):
    """模型提供方接口。实现者只需提供 ``chat``。"""

    name: str

    async def chat(
        self,
        messages: Sequence[Dict[str, Any]],
        *,
        tools: Optional[Sequence[Dict[str, Any]]] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        timeout: float = 120.0,
        purpose: str = "chat",
        model: str = "",
    ) -> LLMResponse:
        ...


def _normalise_messages(messages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把内部消息形状（role/content/tool_calls/tool_call_id）转成 OpenAI chat 形状。"""

    out: List[Dict[str, Any]] = []
    for m in messages:
        role = str(m.get("role") or "")
        item: Dict[str, Any] = {"role": role}
        if m.get("content") is not None:
            item["content"] = m.get("content")
        if role == "assistant" and m.get("tool_calls"):
            item["tool_calls"] = [
                {
                    "id": tc.get("id") or tc.get("call_id") or "",
                    "type": "function",
                    "function": {
                        "name": tc.get("name") or "",
                        "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                    },
                }
                for tc in m["tool_calls"]
            ]
        if role == "tool":
            item["tool_call_id"] = m.get("tool_call_id") or m.get("call_id") or ""
        out.append(item)
    return out


def _normalise_tools(tools: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把内部工具描述（name/description/input_schema）转成 OpenAI function 形状。"""

    out: List[Dict[str, Any]] = []
    for t in tools:
        if "type" in t and "function" in t:
            out.append(dict(t))
            continue
        fn: Dict[str, Any] = {
            "name": t.get("name") or "",
            "description": t.get("description") or "",
            "parameters": t.get("parameters") or t.get("input_schema") or {"type": "object", "properties": {}},
        }
        out.append({"type": "function", "function": fn})
    return out


def _parse_tool_calls(payload: Dict[str, Any]) -> List[ToolCallRequest]:
    calls: List[ToolCallRequest] = []
    for tc in payload.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                parsed = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                parsed = {"__raw__": args}
        elif isinstance(args, dict):
            parsed = args
        else:
            parsed = {}
        calls.append(
            ToolCallRequest(
                call_id=str(tc.get("id") or ""),
                name=str(fn.get("name") or ""),
                arguments=dict(parsed),
            )
        )
    return calls


class OpenAICompatProvider:
    """OpenAI 兼容 ``/chat/completions`` 提供方（adream / deepseek / qwen 等共用）。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        name: str = "openai-compat",
        timeout: float = 120.0,
        transport: Optional[Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]]] = None,
    ) -> None:
        self.base_url = str(base_url or "").rstrip("/")
        self.api_key = str(api_key or "")
        self.model = str(model or "")
        self.name = name
        self.timeout = float(timeout)
        self._transport = transport

    def _url(self) -> str:
        base = self.base_url
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    def _post(self, url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        if self._transport is not None:
            return self._transport(url, headers, payload, timeout)
        import requests  # 延迟导入，便于无网络环境做单元测试

        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 网络层异常统一包装
            raise LLMError(f"request failed: {type(exc).__name__}: {exc}", code="ERR_LLM_NETWORK", retriable=True) from exc
        if resp.status_code >= 400:
            raise LLMError(
                f"HTTP {resp.status_code}: {resp.text[:400]}",
                code="ERR_LLM_HTTP",
                status=resp.status_code,
                retriable=resp.status_code >= 500 or resp.status_code == 429,
            )
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"invalid json response: {exc}", code="ERR_LLM_RESPONSE") from exc

    async def chat(
        self,
        messages: Sequence[Dict[str, Any]],
        *,
        tools: Optional[Sequence[Dict[str, Any]]] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        timeout: float = 120.0,
        purpose: str = "chat",
        model: str = "",
    ) -> LLMResponse:
        payload: Dict[str, Any] = {
            "model": model or self.model,
            "messages": _normalise_messages(messages),
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
        }
        if tools:
            payload["tools"] = _normalise_tools(tools)
            payload["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        started = time.monotonic()
        raw = await asyncio.to_thread(self._post, self._url(), headers, payload, float(timeout or self.timeout))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        choices = raw.get("choices") or []
        message: Dict[str, Any] = (choices[0].get("message") if choices else {}) or {}
        return LLMResponse(
            content=str(message.get("content") or ""),
            tool_calls=_parse_tool_calls(message),
            model=str(raw.get("model") or payload["model"]),
            provider=self.name,
            usage=dict(raw.get("usage") or {}),
            elapsed_ms=elapsed_ms,
            finish_reason=str(choices[0].get("finish_reason") or "") if choices else "",
            raw=raw,
        )


def resolve_config(workspace: str = "", provider: str = "") -> Dict[str, Any]:
    """读取 api.json 里的 provider 配置（复用 direct_api 的解析，含 env 覆盖规则）。

    返回 ``{"provider","base_url","api_key","model"}``；找不到时返回空 base_url，
    由调用方决定报错还是走默认。
    """

    from partner.kernel import ports as _kernel_ports

    cfg = _kernel_ports.api_config_resolver()(provider or "")
    base_url = str(cfg.get("base_url") or cfg.get("url") or "")
    api_key = str(cfg.get("api_key") or cfg.get("key") or "")
    model = str(cfg.get("model") or cfg.get("default_model") or "")
    return {
        "provider": str(cfg.get("provider") or provider or ""),
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
    }


def provider_from_config(cfg: Dict[str, Any], *, name: str = "") -> OpenAICompatProvider:
    base_url = cfg.get("base_url") or ""
    if not base_url:
        raise LLMError("no base_url resolved from config/api.json", code="ERR_LLM_CONFIG")
    return OpenAICompatProvider(
        base_url=base_url,
        api_key=cfg.get("api_key") or "",
        model=cfg.get("model") or "",
        name=name or cfg.get("provider") or "openai-compat",
    )


def build_provider(workspace: str = "", provider: str = "", *, model: str = "") -> OpenAICompatProvider:
    cfg = resolve_config(workspace, provider)
    if model:
        cfg = dict(cfg, model=model)
    return provider_from_config(cfg, name=provider or cfg.get("provider") or "openai-compat")


class SeamRegistry:
    """名字 → 提供方 的注册表，agent loop 按名字取用。"""

    def __init__(self) -> None:
        self._providers: Dict[str, LLMProvider] = {}

    def register(self, provider: LLMProvider) -> None:
        self._providers[provider.name] = provider

    def get(self, name: str = "") -> LLMProvider:
        if name and name in self._providers:
            return self._providers[name]
        if "default" in self._providers:
            return self._providers["default"]
        if self._providers:
            return next(iter(self._providers.values()))
        raise LLMError("no llm provider registered", code="ERR_LLM_CONFIG")
