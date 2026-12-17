"""Execution seam for native subagents.

The manager never calls an LLM itself.  It hands a :class:`SubagentTask` and a
:class:`RunControl` to a *runner*:

``runner.run(task, control) -> RunnerResult | dict``

Two implementations ship here:

* :class:`AgentLoopRunner` (default, production): wraps the existing Partner
  runtime primitives -- ``AgentLoop`` + ``SessionLog`` + ``ToolPipeline`` --
  and registers **only** ``fs_read`` / ``fs_list`` under ``PathGuard`` +
  ``ReadOnlyGuard``.  The child gets its own session log and cannot write
  files, run commands, call CUA, run workflows, or touch parent config /
  approval policy / judges / ledgers.
* Any object/callable with the same ``run(task, control)`` shape is accepted as
  the ``runner=`` argument.  Tests inject a controllable fake runner; the web
  API accepts a manager override for the same purpose.

Control channel semantics (used by the manager):

* ``control.interrupt()`` -> the runner should stop the current turn.  In the
  default runner this is checked before every model step and before every
  tool-approval/pause point; an in-flight HTTP call is not cancelled, so stop
  latency is bounded by one model request.
* ``control.pause()`` / ``control.resume()`` -> the default runner blocks in
  ``wait_if_paused`` before the next model step.
* ``control.drain_steer()`` -> returns parent messages queued while running.
  The default runner injects them as a user message before the next model step
  and marks the corresponding rows delivered.

DSH / Codex / Claude Code / ACP are never used here; subagents are Partner's
own runtime.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

from .models import (
    DEFAULT_CHILD_MAX_STEPS,
    DEFAULT_CHILD_MAX_TOKENS,
    DEFAULT_CHILD_TIMEOUT_SECONDS,
    READ_ONLY_TOOL_NAMES,
    RunnerResult,
    SubagentInterrupted,
    SubagentTask,
    clip_text,
)

SUBAGENT_SYSTEM_PROMPT = (
    "You are a focused subagent inside the Partner workspace. "
    "Answer the single task you are given, use the read-only tools when needed, "
    "and finish with a concise result. You cannot write files, run commands, "
    "change configuration, approve anything, or spawn other agents. "
    "If the parent sends additional instructions while you work, follow them. "
    "Answer in the user's language."
)


@dataclass
class _SteerItem:
    message_id: Optional[int]
    text: str


class RunControl:
    """Thread-safe control channel between the manager and one child attempt."""

    def __init__(
        self,
        *,
        subagent_id: str = "",
        agent_name: str = "",
        on_steer_delivered: Optional[Callable[[List[int]], Any]] = None,
        on_progress: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        self.subagent_id = subagent_id
        self.agent_name = agent_name
        self._cond = threading.Condition()
        self._paused = False
        self._interrupt = threading.Event()
        self._steers: "deque[_SteerItem]" = deque()
        self._on_steer_delivered = on_steer_delivered
        self._on_progress = on_progress

    # -- interrupt / pause --------------------------------------------------

    @property
    def interrupted(self) -> bool:
        return self._interrupt.is_set()

    def is_interrupted(self) -> bool:
        return self._interrupt.is_set()

    def interrupt(self) -> None:
        with self._cond:
            self._paused = False
            self._interrupt.set()
            self._cond.notify_all()

    def raise_if_interrupted(self) -> None:
        if self._interrupt.is_set():
            raise SubagentInterrupted("interrupted by parent")

    @property
    def paused(self) -> bool:
        with self._cond:
            return self._paused

    def pause(self) -> None:
        with self._cond:
            self._paused = True

    def resume(self) -> None:
        with self._cond:
            self._paused = False
            self._cond.notify_all()

    def wait_if_paused(self, *, timeout: Optional[float] = None) -> bool:
        """Block while paused; return ``False`` when interrupted."""
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        with self._cond:
            while self._paused and not self._interrupt.is_set():
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if remaining is not None and remaining <= 0:
                    break
                self._cond.wait(0.05 if remaining is None else min(0.05, remaining))
            return not self._interrupt.is_set()

    # -- steering -----------------------------------------------------------

    def push_steer(self, text: str, *, message_id: Optional[int] = None) -> None:
        with self._cond:
            self._steers.append(_SteerItem(message_id=message_id, text=str(text)))

    def pending_steer_count(self) -> int:
        with self._cond:
            return len(self._steers)

    def drain_steer(self) -> List[str]:
        """Return and consume all queued parent messages (FIFO)."""
        with self._cond:
            items = list(self._steers)
            self._steers.clear()
        if not items:
            return []
        callback = self._on_steer_delivered
        if callback is not None:
            ids = [item.message_id for item in items if item.message_id is not None]
            if ids:
                try:
                    callback(ids)
                except Exception:  # noqa: BLE001 - delivery bookkeeping must not kill a run
                    pass
        return [item.text for item in items]

    # -- progress -----------------------------------------------------------

    def emit(self, stage: str, detail: str = "") -> None:
        callback = self._on_progress
        if callback is None:
            return
        try:
            callback(str(stage or "progress"), clip_text(detail, 400))
        except Exception:  # noqa: BLE001
            pass


class SubagentRunner(Protocol):
    """Minimal runner contract; only ``run`` is required."""

    def run(self, task: SubagentTask, control: RunControl) -> Any:  # pragma: no cover - protocol
        ...


class _ControlledProvider:
    """LLM provider proxy that applies pause/interrupt/steer at each model step."""

    def __init__(self, inner: Any, control: RunControl, *, pre_step: Any = None) -> None:
        self._inner = inner
        self._control = control
        self._pre_step = pre_step

    async def chat(self, messages: List[Dict[str, Any]], **kwargs: Any) -> Any:
        control = self._control
        if self._pre_step is not None:
            self._pre_step()
        if not control.is_interrupted():
            await asyncio.to_thread(control.wait_if_paused)
        control.raise_if_interrupted()
        steers = control.drain_steer()
        if steers:
            note = "父代理追加指令（请在不违背原任务与安全限制的前提下遵守）：\n" + "\n".join(
                f"- {item}" for item in steers
            )
            # ``AgentLoop`` keeps this list across steps, so mutating it here
            # makes the instruction part of the remaining conversation.
            messages.append({"role": "user", "content": note})
        return await self._inner.chat(messages, **kwargs)


class AgentLoopRunner:
    """Default runner: Partner's own AgentLoop + SessionLog + read-only tools.

    The manager creates the child's ``SessionLog`` at spawn and passes its id in
    ``task.child_session_id``; this runner opens that same session so the HUD
    can jump from a timeline node to the child's message trace.
    """

    def __init__(
        self,
        workspace: Any,
        *,
        llm: Any = None,
        model: str = "",
        system_prompt: str = SUBAGENT_SYSTEM_PROMPT,
        max_steps: int = DEFAULT_CHILD_MAX_STEPS,
        max_tokens: int = DEFAULT_CHILD_MAX_TOKENS,
        temperature: float = 0.0,
        timeout: float = DEFAULT_CHILD_TIMEOUT_SECONDS,
        allowed_tools: Sequence[str] = READ_ONLY_TOOL_NAMES,
    ) -> None:
        from pathlib import Path

        self.workspace = Path(workspace).expanduser().resolve()
        self.llm = llm
        self.model = str(model or "")
        self.system_prompt = str(system_prompt or SUBAGENT_SYSTEM_PROMPT)
        self.max_steps = max(1, int(max_steps))
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.timeout = float(timeout)
        allowed = tuple(str(name) for name in allowed_tools)
        forbidden = [name for name in allowed if name not in READ_ONLY_TOOL_NAMES]
        if forbidden:
            raise ValueError(
                "subagent tools are restricted to read-only inspection: "
                f"{sorted(forbidden)} not allowed (allowed: {list(READ_ONLY_TOOL_NAMES)})"
            )
        self.allowed_tools = allowed

    # -- helpers ------------------------------------------------------------

    def _open_session(self, task: SubagentTask):
        from partner.session.log import SessionLog

        sid = str(task.child_session_id or "").strip()
        if sid:
            try:
                return SessionLog.open(self.workspace, sid)
            except Exception:  # noqa: BLE001 - create when the manager's session was pruned
                try:
                    return SessionLog.create(
                        self.workspace, title=task.title or task.name, model=self.model,
                        session_id=sid,
                    )
                except Exception:  # noqa: BLE001
                    pass
        return SessionLog.create(
            self.workspace, title=task.title or task.name, model=self.model)

    def _safety_principal(self, task: SubagentTask):
        """Least-privilege read-only safety principal for one child (2026-12-17).

        Children are additionally restricted by the tool allowlist below; the
        safety policy gives an independent layer: only ``fs.read`` / ``memory``,
        never ``config``/``judge``/``ledger``, kill-switch aware, and tool output
        passes the injection/secret guard.  (Subagent budget caps/parent-child
        spawn accounting remain a documented gap; manager maxActive still applies.)
        """
        from partner.safety.service import get_safety_service

        safety = get_safety_service(self.workspace)
        principal = safety.create_principal(
            f"subagent:{task.name}", role="read_only",
            display_name=str(task.title or task.name)[:120],
        )
        return safety, principal

    def _build_pipeline(self, session: Any, *, safety: Any = None, principal: Any = None,
                        job_id: str = ""):
        from partner.tools.builtin import builtin_tools
        from partner.tools.hooks import PathGuard, ReadOnlyGuard
        from partner.tools.pipeline import ToolPipeline
        from partner.tools.registry import ToolRegistry

        registry = ToolRegistry()
        registered: List[str] = []
        for tool in builtin_tools(self.workspace):
            name = str(getattr(getattr(tool, "descriptor", None), "name", "") or "")
            if name in self.allowed_tools:
                registry.register(tool)
                registered.append(name)
        hooks: list[Any] = [
            PathGuard(self.workspace),
            ReadOnlyGuard(
                allowed_tools=set(registered),
                blocked_side_effects=("execute", "write", "network"),
            ),
        ]
        if safety is not None and principal is not None:
            try:
                safety_hooks = safety.hooks(
                    principal, job_id=str(job_id or ""), tree_id=str(getattr(principal, "tree_id", "") or ""),
                    include_budget=False, approval_mode="manual",
                )
                hooks.extend(list(safety_hooks.get("pre") or []))
                hooks.extend(list(safety_hooks.get("post") or []))
            except Exception:  # noqa: BLE001 - safety wiring must fail closed, not skip silently
                raise
        pipeline = ToolPipeline(
            registry,
            session_log=session,
            hooks=hooks,
            approval=None,  # children have no approval authority at all
        )
        return pipeline, registered

    # -- main ---------------------------------------------------------------

    def run(self, task: SubagentTask, control: RunControl) -> RunnerResult:
        started = time.monotonic()
        if control.is_interrupted():
            return RunnerResult(status="interrupted", elapsed_seconds=0.0)

        from partner.agent.loop import AgentLoop

        try:
            session = self._open_session(task)
            safety, principal = self._safety_principal(task)
            stop = safety.check_kill(scope_id=str(getattr(principal, "id", "") or ""))
            if stop.get("stopped"):
                return RunnerResult(
                    status="failed",
                    error=f"ERR_SUBAGENT_STOPPED: stopped by {stop.get('source')}: {stop.get('reason')}",
                    elapsed_seconds=round(time.monotonic() - started, 3),
                    child_session_id=session.session_id,
                )
            provider = self.llm
            if provider is None:
                from partner.llm.seam import build_provider

                provider = build_provider(str(self.workspace), "", model=self.model)
            pipeline, _registered = self._build_pipeline(
                session, safety=safety, principal=principal, job_id=str(task.name or ""))
            prompt = str(task.prompt or "").strip()
            feedback = list(task.feedback or [])
            if not feedback:
                feedback = control.drain_steer()
            if feedback:
                prompt = (
                    prompt
                    + "\n\n[父代理反馈 / 追加指令]\n"
                    + "\n".join(f"- {item}" for item in feedback)
                )
            def _pre_step() -> None:
                stop_now = safety.check_kill(scope_id=str(getattr(principal, "id", "") or ""))
                if stop_now.get("stopped"):
                    raise RuntimeError(
                        f"stopped by kill switch ({stop_now.get('source')}): {stop_now.get('reason')}")

            loop = AgentLoop(
                _ControlledProvider(provider, control, pre_step=_pre_step),
                pipeline,
                session,
                workspace=str(self.workspace),
                system_prompt=self.system_prompt,
                max_steps=self.max_steps,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                timeout=self.timeout,
            )
            result = asyncio.run(loop.run_turn(prompt, model=self.model))
        except SubagentInterrupted:
            return RunnerResult(
                status="interrupted",
                elapsed_seconds=round(time.monotonic() - started, 3),
            )
        except asyncio.CancelledError:
            return RunnerResult(
                status="interrupted",
                elapsed_seconds=round(time.monotonic() - started, 3),
            )
        except Exception as exc:  # noqa: BLE001 - a failed child is data, never a crash
            return RunnerResult(
                status="failed",
                error=f"ERR_SUBAGENT_RUNNER: {type(exc).__name__}: {exc}",
                elapsed_seconds=round(time.monotonic() - started, 3),
            )

        elapsed = round(time.monotonic() - started, 3)
        if control.is_interrupted():
            return RunnerResult(status="interrupted", elapsed_seconds=elapsed)
        status = "done" if str(result.status) == "done" else "failed"
        error = "" if status == "done" else str(result.error or result.status or "failed")
        usage = dict(result.usage or {})
        cost = 0.0
        raw_cost = usage.get("cost")
        if isinstance(raw_cost, (int, float)):
            cost = float(raw_cost)
        return RunnerResult(
            status=status,
            text=str(result.text or ""),
            error=error,
            usage=usage,
            steps=len(result.steps or []),
            tool_calls=len(result.tool_calls or []),
            elapsed_seconds=elapsed,
            cost=cost,
            child_session_id=str(getattr(session, "session_id", "") or task.child_session_id),
            metadata={"turn_id": str(getattr(result, "turn_id", "") or "")},
        )


__all__ = [
    "AgentLoopRunner",
    "RunControl",
    "SUBAGENT_SYSTEM_PROMPT",
    "SubagentRunner",
]
