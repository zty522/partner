"""最小智能体循环（Agent Loop v1）。

设计目标（2026-12-08 基础架构）：
- 只依赖三个能力缝：``llm``（对话/工具调用）、``tools``（工具流水线）、``session``（会话日志）；
- 循环本身不直接触碰网络、文件或进程 —— 全部经能力缝注入，便于替换与测试；
- 每一步都可从会话日志重放，模型可见的历史由 ``projection.model_messages`` 投影得到；
- 工具执行、审批、超时、审计都在 ``partner.tools.pipeline`` 里，loop 只负责编排。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from partner.kernel import LLMError, LLMProvider, ToolCall

DEFAULT_SYSTEM_PROMPT = (
    "你是 Partner 的研究助手。你诚实、直接，先给结论再给证据。"
    "需要核实事实时调用工具（读文件、列目录、执行只读命令）；"
    "不要编造你无法验证的数字或文件名。回答使用中文。"
)


def _make_tool_call(call_id: str, name: str, arguments: Dict[str, Any], turn_id: str) -> ToolCall:
    """Build the kernel-owned tool call value type (no capability import)."""
    return ToolCall(call_id=call_id, name=name, arguments=dict(arguments or {}), turn_id=turn_id)


@dataclass
class TurnResult:
    text: str
    status: str = "done"  # done | error | max_steps
    steps: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    usage: Dict[str, Any] = field(default_factory=dict)
    elapsed_seconds: float = 0.0
    turn_id: str = ""
    error: str = ""


class AgentLoop:
    """一个 turn = 用户输入 → （工具调用循环）→ 最终回答。"""

    def __init__(
        self,
        llm: LLMProvider,
        tools,
        session_log,
        *,
        workspace: str = "",
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_steps: int = 8,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        timeout: float = 180.0,
        max_seconds: float = 0.0,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.session = session_log
        self.workspace = workspace
        self.system_prompt = system_prompt
        self.max_steps = max(1, int(max_steps))
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.timeout = float(timeout)
        # Wall-clock budget for the whole turn; 0 disables it.  DSH's agent loop
        # has no step cap and runs until the model answers (a 138-step run took
        # ~18 min), so long CUA turns are bounded by time instead of steps.
        self.max_seconds = max(0.0, float(max_seconds or 0.0))

    # ---- 内部辅助 -----------------------------------------------------
    def _append(self, event_type: str, data: Dict[str, Any], *, actor: str = "assistant", turn_id: str = "") -> Any:
        if self.session is None:
            return None
        try:
            return self.session.append(event_type, data, actor=actor, turn_id=turn_id or None)
        except Exception:  # noqa: BLE001 - 日志失败不应该打断对话
            return None

    def _model_messages(self) -> List[Dict[str, Any]]:
        if self.session is None:
            return []
        try:
            from partner.session.projection import model_messages

            return list(model_messages(self.session.events()))
        except Exception:  # noqa: BLE001 - 投影不可用时退化为空历史
            return []

    def _tool_descriptors(self) -> List[Dict[str, Any]]:
        if self.tools is None:
            return []
        try:
            return list(self.tools.describe())
        except Exception:  # noqa: BLE001
            return []

    async def _final_answer(self, messages: List[Dict[str, Any]], *, model: str,
                            usage: Dict[str, Any], stop_reason: str = "step") -> Tuple[str, str]:
        """One tool-free call after the step budget is exhausted.

        Returns ``(text, error)``: a non-empty ``text`` is a usable final answer;
        otherwise ``error`` explains why the forced conclusion failed and the
        caller keeps the ``max_steps`` result.  Tools are never offered here, so
        a model that still asks for tools cannot trigger further execution.
        """
        if stop_reason == "time":
            budget = f"你已达到本轮时间预算上限（约 {self.max_seconds:.0f} 秒）"
        else:
            budget = f"你已达到工具步数上限（{self.max_steps} 步）"
        messages.append(
            {
                "role": "user",
                "content": (
                    f"{budget}；不要再调用任何工具。"
                    "基于上面已经执行的操作与已有输出给出最终答复：完成了什么、结果在哪"
                    "（路径/大小/内容等，仅写已有输出能确认的）、哪些没做或未确认。"
                    "不要声称没有验证过的事情。"
                ),
            }
        )
        try:
            response = await self.llm.chat(
                messages,
                tools=None,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                timeout=self.timeout,
                model=model,
                purpose="agent_turn",
            )
        except Exception as exc:  # noqa: BLE001 - a failed conclusion must keep max_steps
            return "", f"final answer failed: {type(exc).__name__}: {exc}"
        if response is None:
            return "", "final answer empty"
        response_usage = getattr(response, "usage", None) or {}
        for k, v in response_usage.items():
            if isinstance(v, (int, float)):
                usage[k] = usage.get(k, 0) + v
        content = getattr(response, "content", "") or ""
        if isinstance(content, str) and content.strip():
            return content, ""
        return "", "final answer empty"

    # ---- 主循环 -------------------------------------------------------
    async def run_turn(self, user_text: str, *, model: str = "") -> TurnResult:
        started = time.monotonic()
        turn_id = "turn_" + uuid.uuid4().hex[:12]
        message_id = "msg_" + uuid.uuid4().hex[:12]
        answer_id = "msg_" + uuid.uuid4().hex[:12]
        steps: List[Dict[str, Any]] = []
        executed: List[Dict[str, Any]] = []
        usage: Dict[str, Any] = {}

        self._append("turn/started", {"message_id": message_id, "text": user_text, "model": model}, actor="user", turn_id=turn_id)
        self._append("message/user", {"message_id": message_id, "text": user_text}, actor="user", turn_id=turn_id)

        messages: List[Dict[str, Any]] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.extend(self._model_messages())

        text = ""
        status = "done"
        error = ""
        try:
            stop_reason = ""  # "" answered; "step" step budget used up; "time" wall-clock budget
            answered = False
            for step_index in range(1, self.max_steps + 1):
                if self.max_seconds > 0 and (time.monotonic() - started) >= self.max_seconds:
                    stop_reason = "time"
                    break
                response = await self.llm.chat(
                    messages,
                    tools=self._tool_descriptors() or None,
                    max_tokens=self.max_tokens,
                    temperature=self.temperature,
                    timeout=self.timeout,
                    model=model,
                    purpose="agent_turn",
                )
                if response.usage:
                    for k, v in response.usage.items():
                        if isinstance(v, (int, float)):
                            usage[k] = usage.get(k, 0) + v
                if not response.tool_calls:
                    text = response.content or ""
                    answered = True
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": response.content or "",
                        "tool_calls": [
                            {"id": tc.call_id, "name": tc.name, "arguments": tc.arguments}
                            for tc in response.tool_calls
                        ],
                    }
                )
                pending_images: list[dict[str, Any]] = []
                for tc in response.tool_calls:
                    step = {
                        "step": step_index,
                        "tool": tc.name,
                        "call_id": tc.call_id,
                        "arguments": tc.arguments,
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    }
                    if self.tools is not None:
                        try:
                            result = await self.tools.call(
                                _make_tool_call(tc.call_id, tc.name, tc.arguments, turn_id)
                            )
                            step["ok"] = bool(result.ok)
                            step["error"] = result.error
                            step["detail"] = self._tool_detail(result)
                        except Exception as exc:  # noqa: BLE001
                            step["ok"] = False
                            step["error"] = f"ERR_TOOL_DISPATCH: {type(exc).__name__}: {exc}"
                            result = None
                    else:
                        result = None
                        step["ok"] = False
                        step["error"] = "ERR_TOOL_NOT_AVAILABLE"
                    steps.append(step)
                    executed.append(step)
                    self._append(
                        "work/step",
                        {
                            "message_id": answer_id,
                            "job_id": turn_id,
                            "step": step_index,
                            "label": f"工具 {tc.name}",
                            "detail": step.get("detail") or step.get("error") or "",
                        },
                        actor="assistant",
                        turn_id=turn_id,
                    )
                    tool_content = step.get("detail") or step.get("error") or ""
                    messages.append({"role": "tool", "tool_call_id": tc.call_id, "content": tool_content})
                    # Tools may return already-sanitised image content (CUA
                    # screenshots).  Feed it back as a user image message so a
                    # vision-capable provider can inspect the actual screen.
                    if result is not None:
                        meta = getattr(result, "meta", None) or {}
                        pending_images.extend(meta.get("model_images") or [])
                # Every tool result must immediately follow the assistant
                # tool_calls message.  Append screenshots only after the whole
                # batch has been answered; inserting a user image between tool
                # results causes provider "insufficient tool messages" errors.
                if pending_images:
                    messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "以下是工具返回的截图，请结合截图继续完成用户请求。"},
                            *pending_images,
                        ],
                    })
            if not answered:
                stop_reason = stop_reason or "step"
            # Every step used tools (or the wall-clock budget ran out).  Give
            # the model one tool-free chance to turn what it already observed
            # into the final answer instead of discarding a completed action.
            if stop_reason:
                forced_text, forced_error = await self._final_answer(
                    messages, model=model, usage=usage, stop_reason=stop_reason)
                if forced_text:
                    status = "done"
                    text = forced_text
                else:
                    if stop_reason == "time":
                        status = "time_budget"
                        text = (f"已达到本轮时间上限（约 {self.max_seconds:.0f} 秒），"
                                "先给出当前能确认的结论。")
                    else:
                        status = "max_steps"
                        text = f"已达到工具调用上限（{self.max_steps} 步），先给出当前能确认的结论。"
                    error = forced_error or "final answer empty"
        except LLMError as exc:
            status = "error"
            error = f"{exc.code}: {exc}"
            text = ""
            self._append("error", {"code": exc.code, "message": str(exc)}, actor="system", turn_id=turn_id)
        except Exception as exc:  # noqa: BLE001
            status = "error"
            error = f"ERR_AGENT_LOOP: {type(exc).__name__}: {exc}"
            self._append("error", {"code": "ERR_AGENT_LOOP", "message": error}, actor="system", turn_id=turn_id)

        if status == "done" and not text:
            status = "error"
            error = error or "模型返回了空内容"
        elapsed = round(time.monotonic() - started, 3)
        self._append(
            "message/assistant",
            {"message_id": answer_id, "text": text, "status": "done" if status == "done" else "error", "model": model, "usage": usage, "elapsed_seconds": elapsed},
            actor="assistant",
            turn_id=turn_id,
        )
        self._append(
            "turn/ended",
            {"reason": "answered" if status == "done" else "error"},
            actor="user",
            turn_id=turn_id,
        )
        return TurnResult(
            text=text,
            status=status,
            steps=steps,
            tool_calls=executed,
            usage=usage,
            elapsed_seconds=elapsed,
            turn_id=turn_id,
            error=error,
        )

    @staticmethod
    def _tool_detail(result) -> str:
        if result is None:
            return ""
        parts: List[str] = []
        for item in getattr(result, "content", []) or []:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                else:
                    parts.append(f"[{item.get('type')}]")
        return "\n".join(parts)[:4000]


def run_turn_sync(loop: AgentLoop, user_text: str, *, model: str = "") -> TurnResult:
    """同步调用包装（给 web 的后台线程用）。"""

    return asyncio.run(loop.run_turn(user_text, model=model))
