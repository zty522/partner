"""Tool execution pipeline v1.

Everything that calls a tool goes through :class:`ToolPipeline`:

    tool/call (session log first)
      -> tools/pre-execute   (waterfall policy hooks, may deny / ask / replace)
      -> monotonic guard     (a deny/ask can never be loosened by a later hook)
      -> approval            (one-shot; no approver == denial)
      -> tools/execute       (timeout + at most one retry for pure tools)
      -> tool body
      -> tools/post-execute  (waterfall hooks may replace the result)
      -> output truncation   (head/tail, meta.truncated=True)
      -> tool/result (session log, exactly once per call_id)
      -> ToolResult

The pipeline never raises for tool failures: internal exceptions become
``ok=False, error="ERR_TOOL_INTERNAL: ..."``.  Only ``asyncio.CancelledError``
propagates (cooperative cancellation must stay possible).

Spec: ``docs/spec/tool_pipeline.md``.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Iterable, Mapping, Protocol

from .descriptor import ToolDescriptor
from .errors import (
    ERR_TOOL_DENIED,
    ERR_TOOL_INTERNAL,
    ERR_TOOL_NOT_FOUND,
    ERR_TOOL_SCHEMA,
    ERR_TOOL_TIMEOUT,
    ToolError,
)

logger = logging.getLogger(__name__)

# TODO(tool-pipeline): replace the local fallback validator with Lead's
# ``partner.agent.spec_validate.validate(instance, schema)`` once that module
# lands (parallel development).  Import is attempted first; failure is silent
# and the local subset validator below is used instead.
try:  # pragma: no cover - depends on parallel work landing
    from partner.agent.spec_validate import validate as _lead_validate  # type: ignore
except Exception:  # noqa: BLE001 - ImportError today, any import error later
    _lead_validate = None

DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024
_HEAD_RATIO = 0.6  # of the byte budget, see _truncate_result()
_MAX_FINALIZED_CALL_IDS = 10_000
_SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)",
    re.IGNORECASE,
)
_MAX_LOGGED_STRING = 512

#: The fixed, non-reorderable tool-call stages (see docs/spec/tool_pipeline.md).
PIPELINE_STAGES = (
    "call_logged",
    "pre_execute",
    "monotonic_guards",
    "approval",
    "execute",
    "post_execute",
    "normalize",
    "result_frozen",
)


# ---------------------------------------------------------------------------
# Data structures (spec §2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]
    turn_id: str | None = None


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    ok: bool
    content: list[dict[str, Any]]
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HookOutcome:
    action: str  # "allow" | "deny" | "ask" | "replace"
    reason: str = ""
    arguments: dict[str, Any] | None = None
    result: ToolResult | None = None


_HOOK_ACTIONS = frozenset({"allow", "deny", "ask", "replace"})


class Approval(Protocol):
    """One-shot approval source injected by the agent loop."""

    async def request(self, call: ToolCall) -> bool:  # pragma: no cover - protocol
        ...


# ---------------------------------------------------------------------------
# Argument schema validation (spec §3 hard constraint 1)
# ---------------------------------------------------------------------------

_JSON_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, (list, tuple)),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _json_type_ok(value: Any, expected: str) -> bool:
    check = _JSON_TYPE_CHECKS.get(expected)
    return True if check is None else check(value)


def _join_path(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _validate_args_local(
    instance: Any,
    schema: Any,
    path: str = "",
    errors: list[str] | None = None,
    depth: int = 0,
) -> list[str]:
    """Validate ``instance`` against the JSON-Schema subset the spec allows.

    Returns paths like ``"path: required"`` / ``"timeout: expected integer"``.
    Deliberately small: enough for tool ``inputs``; not a general validator.
    """
    if errors is None:
        errors = []
    if depth > 32:  # defensive against self-referential schemas
        return errors
    if not isinstance(schema, dict):
        return errors

    declared = schema.get("type")
    if declared is not None:
        types = declared if isinstance(declared, (list, tuple)) else [declared]
        if not any(_json_type_ok(instance, t) for t in types if isinstance(t, str)):
            errors.append(f"{path or '(root)'}: expected {'|'.join(str(t) for t in types)}")
            return errors

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path or '(root)'}: must equal {schema['const']!r}")

    enum = schema.get("enum")
    if isinstance(enum, (list, tuple)) and instance not in enum:
        errors.append(f"{path or '(root)'}: must be one of {list(enum)!r}")

    if isinstance(instance, str):
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if isinstance(min_len, int) and len(instance) < min_len:
            errors.append(f"{path or '(root)'}: shorter than {min_len} characters")
        if isinstance(max_len, int) and len(instance) > max_len:
            errors.append(f"{path or '(root)'}: longer than {max_len} characters")
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                if re.search(pattern, instance) is None:
                    errors.append(f"{path or '(root)'}: does not match pattern {pattern}")
            except re.error:
                pass

    if isinstance(instance, dict):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        required = schema.get("required")
        if isinstance(required, (list, tuple)):
            for key in required:
                if key not in instance:
                    errors.append(f"{_join_path(path, str(key))}: required")
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in properties:
                    errors.append(f"{_join_path(path, str(key))}: additional property not allowed")
        for key, value in instance.items():
            if key in properties:
                _validate_args_local(
                    value, properties[key], _join_path(path, str(key)), errors, depth + 1
                )
    elif isinstance(instance, (list, tuple)):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, value in enumerate(instance):
                _validate_args_local(
                    value, items, f"{path or '(root)'}[{index}]", errors, depth + 1
                )

    return errors


def _normalize_validation_result(raw: Any) -> list[str]:
    """Coerce the possible return shapes of a validator into ``list[str]``."""
    if raw is None:
        return []
    if isinstance(raw, bool):
        return [] if raw else ["(root): arguments do not match schema"]
    if isinstance(raw, (list, tuple, set)):
        return [str(item) for item in raw if str(item)]
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, Mapping):
        inner = raw.get("errors")
        if isinstance(inner, (list, tuple)):
            return [str(item) for item in inner]
        if raw.get("ok") is False:
            return ["(root): arguments do not match schema"]
        return []
    return []


def validate_arguments(instance: Any, schema: Any) -> list[str]:
    """Validate call arguments, preferring Lead's ``spec_validate.validate``.

    Returns a list of error paths (empty == valid).  The local fallback keeps
    the pipeline usable while ``partner.agent.spec_validate`` is being
    developed in parallel.
    """
    if _lead_validate is not None:
        try:
            return _normalize_validation_result(_lead_validate(instance, schema))
        except Exception:  # noqa: BLE001 - validator unavailable/incompatible
            logger.debug("spec_validate failed; using local fallback", exc_info=True)
    return _validate_args_local(instance, schema)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _redact_arguments(value: Any, *, max_string: int = _MAX_LOGGED_STRING) -> Any:
    """Redact secrets and clip long strings before an arguments value is logged."""
    if isinstance(value, Mapping):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.search(str(key)):
                redacted[key] = "***"
            else:
                redacted[key] = _redact_arguments(item, max_string=max_string)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redact_arguments(item, max_string=max_string) for item in value]
    if isinstance(value, str) and len(value) > max_string:
        return value[:max_string] + f"…(clipped, {len(value)} chars)"
    return value


def _clip_utf8_head(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")


def _clip_utf8_tail(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return text.encode("utf-8")[-max_bytes:].decode("utf-8", "ignore")


def _content_text_bytes(content: Iterable[dict[str, Any]]) -> int:
    total = 0
    for part in content:
        if isinstance(part, Mapping) and part.get("type") == "text":
            total += len(str(part.get("text") or "").encode("utf-8"))
    return total


def _truncate_result(result: ToolResult, max_bytes: int) -> ToolResult:
    """Middle-truncate text content so the head and tail both survive.

    Budget interpretation: the *result* must stay within ``max_bytes``.  The
    head keeps 60% of the budget, the tail keeps the rest; the spec's
    "保留头尾各 60%" is applied to the head budget (keeping 60%+60% of the
    nominal limit would land at 1.2x the limit, i.e. not a truncation).
    """
    if max_bytes <= 0:
        return result
    total = _content_text_bytes(result.content)
    if total <= max_bytes:
        return result

    text_parts = [
        str(part.get("text") or "")
        for part in result.content
        if isinstance(part, Mapping) and part.get("type") == "text"
    ]
    raw_text = "".join(text_parts)
    marker = f"\n…[truncated: {total} bytes > {max_bytes} byte budget]…\n"
    marker_bytes = len(marker.encode("utf-8"))
    if max_bytes <= marker_bytes + 2:
        marker = "…"
        marker_bytes = len(marker.encode("utf-8"))
    available = max(0, max_bytes - marker_bytes)
    head_budget = int(available * _HEAD_RATIO)
    tail_budget = available - head_budget

    new_text = _clip_utf8_head(raw_text, head_budget) + marker + _clip_utf8_tail(
        raw_text, tail_budget
    )
    non_text = [
        dict(part) for part in result.content if not (isinstance(part, Mapping) and part.get("type") == "text")
    ]
    content: list[dict[str, Any]] = [{"type": "text", "text": new_text}] + non_text
    meta = dict(result.meta or {})
    meta["truncated"] = True
    return replace(result, content=content, meta=meta)


def _json_safe(value: Any) -> Any:
    """Snapshot a value into JSON-serializable data (tool results may contain
    bytes/objects; the frozen result must always be storable/loggable)."""
    import json

    def _default(item: Any) -> str:
        if isinstance(item, (bytes, bytearray)):
            return "<bytes:%d>" % len(item)
        return str(item)

    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=_default))
    except (TypeError, ValueError):
        return str(value)


def _freeze_result(result: ToolResult) -> ToolResult:
    """Normalize -> frozen JSON snapshot.  Only ``content`` may change downstream
    (post-hooks); after this stage the result is immutable data."""
    content = _json_safe(result.content)
    if not isinstance(content, list):
        content = [{"type": "text", "text": str(content)}]
    meta = _json_safe(result.meta or {})
    if not isinstance(meta, dict):
        meta = {}
    meta["frozen"] = True
    meta["is_error"] = not bool(result.ok)
    return replace(result, content=content, meta=meta)


def _coerce_hook_outcome(raw: Any) -> HookOutcome:
    if isinstance(raw, HookOutcome):
        outcome = raw
    elif isinstance(raw, Mapping):
        outcome = HookOutcome(
            action=str(raw.get("action", "deny")),
            reason=str(raw.get("reason") or ""),
            arguments=raw.get("arguments"),
            result=raw.get("result"),
        )
    else:
        raise TypeError(f"hook must return HookOutcome/None, got {type(raw).__name__}")
    if outcome.action not in _HOOK_ACTIONS:
        # Unknown actions fail closed: a policy hook that misbehaves must not
        # accidentally open the gate.
        return HookOutcome("deny", f"invalid hook action: {outcome.action!r}")
    return outcome


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


class ToolPipeline:
    """Single execution path for every tool call (see module docstring)."""

    def __init__(
        self,
        registry: Any,
        session_log: Any = None,
        hooks: Any = None,
        approval: Approval | None = None,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        stage_observer: Callable[[str], None] | None = None,
    ) -> None:
        self.registry = registry
        self.session_log = session_log
        self.hooks = hooks
        self.approval = approval
        self.max_output_bytes = int(max_output_bytes)
        self.stage_observer = stage_observer
        self._result_call_ids: set[str] = set()

    def _stage(self, name: str) -> None:
        """Notify the optional observer; never let observation break a call."""
        if self.stage_observer is None:
            return
        try:
            self.stage_observer(name)
        except Exception:  # noqa: BLE001 - observability must not break tools
            logger.debug("stage observer failed for %s", name, exc_info=True)

    # -- public API ---------------------------------------------------------

    async def call(self, call: ToolCall) -> ToolResult:
        """Run the full pipeline; never raises for tool failures."""
        started = time.perf_counter()
        self._log_call(call)
        self._stage("call_logged")
        try:
            result = await self._run(call)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - last-resort containment
            logger.exception("tool pipeline crashed for %s", getattr(call, "name", "?"))
            result = self._failure(
                call, ERR_TOOL_INTERNAL, f"{type(exc).__name__}: {exc}", attempts=0
            )

        meta = dict(result.meta or {})
        meta["duration_ms"] = int((time.perf_counter() - started) * 1000)
        meta.setdefault("attempts", 0)
        meta.setdefault("truncated", False)
        meta.setdefault("approval", "auto")
        result = replace(result, meta=meta)
        self._log_result(call, result)
        return result

    def call_sync(self, call: ToolCall) -> ToolResult:
        """Sync wrapper for callers without an event loop (CLI/tests/tools)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.call(call))

        # Already inside a loop: run the coroutine in a private thread/loop so
        # this helper stays safe to call from sync callbacks.
        box: dict[str, Any] = {}

        def _runner() -> None:
            try:
                box["result"] = asyncio.run(self.call(call))
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller
                box["error"] = exc

        thread = threading.Thread(target=_runner, name="tool-pipeline-call-sync")
        thread.start()
        thread.join()
        if "error" in box:
            raise box["error"]
        return box["result"]

    def describe(self) -> list[dict[str, Any]]:
        """The ``tools`` array handed to the model."""
        try:
            return list(self.registry.describe_all())
        except Exception:  # noqa: BLE001 - describe() must not break a turn
            logger.exception("tool registry describe_all failed")
            return []

    # -- pipeline stages ----------------------------------------------------

    async def _run(self, call: ToolCall) -> ToolResult:
        # Stage 0: locate the tool.
        try:
            tool = self.registry.get(call.name)
        except ToolError as exc:
            return self._failure(call, exc.code, exc.message, attempts=0)
        except Exception as exc:  # noqa: BLE001 - broken registry
            return self._failure(
                call, ERR_TOOL_INTERNAL, f"registry lookup failed: {exc}", attempts=0
            )
        descriptor: ToolDescriptor = tool.descriptor

        # Stage 1: arguments schema (tool body never runs on invalid args).
        errors = validate_arguments(call.arguments, descriptor.inputs)
        if errors:
            return self._failure(call, ERR_TOOL_SCHEMA, errors[0], attempts=0)

        ctx: dict[str, Any] = {
            "call": call,
            "call_id": call.call_id,
            "turn_id": call.turn_id,
            "descriptor": descriptor,
            "tool": tool,
            "registry": self.registry,
            "pipeline": self,
        }

        # Stage 2: pre-execute waterfall + monotonic guard.
        self._stage("pre_execute")
        outcome = await self._run_pre_hooks(call, ctx)
        self._stage("monotonic_guards")
        if outcome.arguments is not None and outcome.action == "replace":
            # A policy rewrote the arguments: re-validate them and re-run the
            # policy chain once so a later guard always sees the final args
            # (prevents "replace bypasses PathGuard" style holes).
            await self._log_event(
                "tool/call",
                {
                    "call_id": call.call_id,
                    "tool": call.name,
                    "arguments": _redact_arguments(outcome.arguments),
                    "phase": "replaced",
                },
                turn_id=call.turn_id,
            )
            replacement_errors = validate_arguments(outcome.arguments, descriptor.inputs)
            if replacement_errors:
                return self._failure(call, ERR_TOOL_SCHEMA, replacement_errors[0], attempts=0)
            call = replace(call, arguments=dict(outcome.arguments))
            ctx["call"] = call
            second = await self._run_pre_hooks(call, ctx)
            if second.action == "deny":
                return self._failure(
                    call, ERR_TOOL_DENIED, second.reason or "denied by policy hook", attempts=0
                )
            if second.action == "ask":
                outcome = second
            elif second.action == "replace":
                # Do not loop forever: accept the newest arguments, drop any
                # hook-provided result (policy loops are a configuration bug).
                call = replace(call, arguments=dict(second.arguments or call.arguments))
                ctx["call"] = call
                outcome = HookOutcome("allow")
            else:
                outcome = second if second.action != "allow" else outcome

        if outcome.action == "deny":
            return self._failure(
                call, ERR_TOOL_DENIED, outcome.reason or "denied by policy hook", attempts=0
            )

        # Stage 3: approval (one-shot; no approver == deny).
        self._stage("approval")
        approval_needed = bool(descriptor.requires_approval) or outcome.action == "ask"
        approval_state = "auto"
        if approval_needed:
            granted, reason = await self._request_approval(call, descriptor)
            if not granted:
                message = "approval unavailable" if not reason else reason
                if outcome.action == "ask" and outcome.reason:
                    message = f"{message} (policy: {outcome.reason})"
                return self._failure(
                    call, ERR_TOOL_DENIED, message, attempts=0, approval="denied"
                )
            approval_state = "granted"

        # Stage 4: execute (or take the pre-hook-provided result).
        self._stage("execute")
        self._emit_cap(call, descriptor)
        if outcome.result is not None:
            result = self._normalize_tool_result(outcome.result, call)
            attempts = 0
        else:
            result, attempts = await self._execute(tool, call, ctx, descriptor, call.arguments)
        self._stage("post_execute")
        post_result = await self._run_post_hooks(call, result, ctx)
        self._stage("normalize")
        normalized = _truncate_result(post_result, self.max_output_bytes)

        meta = dict(normalized.meta or {})
        meta["attempts"] = attempts
        meta.setdefault("truncated", False)
        meta["approval"] = approval_state
        final = replace(normalized, meta=meta)
        self._stage("result_frozen")
        return _freeze_result(final)

    # -- hooks --------------------------------------------------------------

    def _pre_hooks(self) -> list[Any]:
        return self._split_hooks()[0]

    def _post_hooks(self) -> list[Any]:
        return self._split_hooks()[1]

    def _split_hooks(self) -> tuple[list[Any], list[Any]]:
        """Accept None / list / {"pre":[],"post":[]} / object with .pre/.post."""
        hooks = self.hooks
        if hooks is None:
            return [], []
        if isinstance(hooks, Mapping):
            return list(hooks.get("pre") or ()), list(hooks.get("post") or ())
        if isinstance(hooks, (list, tuple, set)):
            pre: list[Any] = []
            post: list[Any] = []
            for hook in hooks:
                stage = getattr(hook, "stage", None)
                if stage is None and isinstance(hook, Mapping):
                    stage = hook.get("stage")
                (post if stage == "post" else pre).append(hook)
            return pre, post
        return list(getattr(hooks, "pre", ()) or ()), list(getattr(hooks, "post", ()) or ())

    async def _run_pre_hooks(self, call: ToolCall, ctx: dict[str, Any]) -> HookOutcome:
        """Waterfall the pre hooks and fold decisions monotonically.

        A hook receives ``(call, ctx, next)``; returning ``None`` means
        ``next()``.  Every non-None decision is recorded, then folded so a
        ``deny`` (or ``ask``) can never be loosened by an outer/later
        ``allow``: hooks may only tighten policy, never open it.
        """
        hooks = self._pre_hooks()
        if not hooks:
            return HookOutcome("allow")
        decisions: list[HookOutcome] = []

        async def run(index: int, current: ToolCall) -> HookOutcome:
            if index >= len(hooks):
                return HookOutcome("allow")
            state: dict[str, Any] = {"called": False, "result": None}

            async def nxt() -> HookOutcome:
                if not state["called"]:
                    state["called"] = True
                    state["result"] = await run(index + 1, current)
                return state["result"]

            raw = hooks[index](current, ctx, nxt)
            if inspect.isawaitable(raw):
                raw = await raw
            if raw is None:
                return state["result"] if state["called"] else await nxt()
            outcome = _coerce_hook_outcome(raw)
            decisions.append(outcome)
            return outcome

        await run(0, call)
        return self._fold_pre_decisions(decisions)

    @staticmethod
    def _fold_pre_decisions(decisions: list[HookOutcome]) -> HookOutcome:
        for decision in decisions:
            if decision.action == "deny":
                return decision
        for decision in decisions:
            if decision.action == "ask":
                return decision
        replacements = [item for item in decisions if item.action == "replace"]
        if replacements:
            return replacements[-1]
        return HookOutcome("allow")

    async def _run_post_hooks(
        self, call: ToolCall, result: ToolResult, ctx: dict[str, Any]
    ) -> ToolResult:
        hooks = self._post_hooks()
        if not hooks:
            return self._normalize_tool_result(result, call)

        async def run(index: int, current: ToolResult) -> ToolResult:
            if index >= len(hooks):
                return current
            state: dict[str, Any] = {"called": False, "result": None}

            async def nxt() -> ToolResult:
                if not state["called"]:
                    state["called"] = True
                    state["result"] = await run(index + 1, current)
                return state["result"]

            raw = hooks[index](call, current, ctx, nxt)
            if inspect.isawaitable(raw):
                raw = await raw
            if raw is None:
                return state["result"] if state["called"] else await nxt()
            if isinstance(raw, ToolResult):
                return raw
            if isinstance(raw, HookOutcome):
                if raw.result is not None:
                    return raw.result
                return state["result"] if state["called"] else await nxt()
            raise TypeError(f"post hook must return ToolResult/None, got {type(raw).__name__}")

        processed = await run(0, result)
        return self._normalize_tool_result(processed, call)

    # -- approval / execution ----------------------------------------------

    async def _request_approval(self, call: ToolCall, descriptor: Any = None) -> tuple[bool, str]:
        approval = self.approval
        request = getattr(approval, "request", None)
        if request is None:
            return False, ""
        try:
            try:
                outcome = request(call, descriptor)
            except TypeError:
                # Older/one-arg providers (e.g. partner.web approvals).
                outcome = request(call)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return bool(outcome), ""
        except Exception as exc:  # noqa: BLE001 - an approval bug must not open the gate
            logger.warning("approval request failed for %s: %s", call.name, exc)
            return False, f"approval error: {exc}"

    async def _execute(
        self,
        tool: Any,
        call: ToolCall,
        ctx: dict[str, Any],
        descriptor: ToolDescriptor,
        arguments: dict[str, Any],
    ) -> tuple[ToolResult, int]:
        """Run the tool body with timeout and at most one pure-tool retry."""
        timeout_seconds = float(descriptor.timeout_seconds)
        attempts = 0

        async def invoke() -> Any:
            outcome = tool.execute(call, ctx)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return outcome

        while True:
            attempts += 1
            try:
                raw = await asyncio.wait_for(invoke(), timeout=timeout_seconds)
                result = self._normalize_tool_result(raw, call)
            except asyncio.TimeoutError:
                return (
                    self._failure(
                        call,
                        ERR_TOOL_TIMEOUT,
                        f"{timeout_seconds:g}s",
                        attempts=attempts,
                    ),
                    attempts,
                )
            except ToolError as exc:
                result = self._failure(call, exc.code, exc.message, attempts=attempts)
            except Exception as exc:  # noqa: BLE001 - tool bugs are data, not crashes
                result = self._failure(
                    call, ERR_TOOL_INTERNAL, f"{type(exc).__name__}: {exc}", attempts=attempts
                )

            if result.ok:
                return self._normalize_tool_result(result, call), attempts
            # Retry once, only for side-effect-free tools whose failure was an
            # internal one (ERR_TOOL_INTERNAL) -- never retry denials/timeouts
            # and never replay a tool that changed the world.
            if (
                attempts < 2
                and descriptor.side_effects == "none"
                and str(result.error or "").startswith(ERR_TOOL_INTERNAL)
            ):
                logger.debug("retrying pure tool %s after internal error", call.name)
                continue
            return self._normalize_tool_result(result, call), attempts

    # -- result helpers -----------------------------------------------------

    @staticmethod
    def _normalize_tool_result(raw: Any, call: ToolCall) -> ToolResult:
        if not isinstance(raw, ToolResult):
            raise ToolError(
                ERR_TOOL_INTERNAL,
                f"tool returned {type(raw).__name__}, expected ToolResult",
            )
        return replace(raw, call_id=call.call_id, name=call.name)

    def _failure(
        self,
        call: ToolCall,
        code: str,
        message: str,
        *,
        attempts: int = 0,
        approval: str = "auto",
    ) -> ToolResult:
        error_text = f"{code}: {message}" if message else code
        return ToolResult(
            call_id=getattr(call, "call_id", ""),
            name=getattr(call, "name", ""),
            ok=False,
            content=[],
            error=error_text,
            meta={
                "attempts": attempts,
                "truncated": False,
                "approval": approval,
            },
        )

    # -- session log --------------------------------------------------------

    def _emit_cap(self, call: ToolCall, descriptor: Any) -> None:
        """Emit cap.* audit events before the tool body runs (best effort)."""
        try:
            from partner.kernel.cap_events import emit

            name = str(getattr(call, "name", ""))
            side_effects = str(getattr(descriptor, "side_effects", ""))
            arguments = dict(call.arguments or {})
            if name.startswith("fs_") and (side_effects == "write" or "write" in name):
                # Do not copy file content into the audit event; path+tools are
                # enough to reconstruct intent without leaking payloads.
                emit(self.session_log, "cap/fs/write-intent",
                     {"call_id": call.call_id, "tool": name,
                      "path": str(arguments.get("path") or "")[:500]})
            elif name in {"shell_exec", "shell_run"} or side_effects == "execute":
                emit(self.session_log, "cap/shell/pre-execute",
                     {"call_id": call.call_id, "tool": name,
                      "command": str(arguments.get("command") or "")[:500]})
        except Exception:  # noqa: BLE001 - audit is best effort
            logger.debug("cap event emission failed", exc_info=True)

    def _log_call(self, call: ToolCall) -> None:
        self._log_event(
            "tool/call",
            {
                "call_id": call.call_id,
                "tool": call.name,
                "arguments": _redact_arguments(call.arguments),
            },
            turn_id=call.turn_id,
        )

    def _log_result(self, call: ToolCall, result: ToolResult) -> None:
        call_id = getattr(call, "call_id", "")
        # Hard constraint 6: exactly one tool/result event per call_id.
        if call_id in self._result_call_ids:
            return
        if len(self._result_call_ids) >= _MAX_FINALIZED_CALL_IDS:
            self._result_call_ids.clear()
        self._result_call_ids.add(call_id)
        data: dict[str, Any] = {
            "call_id": call_id,
            "tool": call.name,
            "ok": result.ok,
            "content": result.content,
            "duration_ms": (result.meta or {}).get("duration_ms", 0),
        }
        if result.error:
            data["error"] = result.error
        self._log_event("tool/result", data, turn_id=call.turn_id)

    def _log_event(
        self, event_type: str, data: dict[str, Any], *, turn_id: str | None = None
    ) -> None:
        """Append one session event; logging problems never break a call.

        The pipeline owns only this duck-typed contract: ``append(type, data,
        actor=..., turn_id=...)``.  ``partner.session.SessionLog`` matches it;
        older/fake sinks that only accept ``(type, data)`` or a single event
        dict are tolerated for parallel-development robustness.
        """
        log = self.session_log
        if log is None:
            return
        actor = "assistant"
        try:
            append = getattr(log, "append", None)
            if callable(append):
                attempts: list[Callable[[], Any]] = []
                if turn_id:
                    attempts.append(
                        lambda: append(event_type, data, actor=actor, turn_id=turn_id)
                    )
                attempts.append(lambda: append(event_type, data, actor=actor))
                attempts.append(lambda: append(event_type, data))
                attempts.append(
                    lambda: append({"type": event_type, "data": data, "actor": actor})
                )
                for attempt in attempts:
                    try:
                        attempt()
                        return
                    except TypeError:
                        continue
                return
            writer = getattr(log, "write", None) or getattr(log, "record", None)
            if callable(writer):
                writer(event_type, data)
                return
            if callable(log):
                log(event_type, data)
        except Exception:  # noqa: BLE001 - audit failure is not call failure
            logger.debug("session log append failed for %s", event_type, exc_info=True)


__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "PIPELINE_STAGES",
    "Approval",
    "HookOutcome",
    "ToolCall",
    "ToolPipeline",
    "ToolResult",
    "validate_arguments",
]
