"""Shared vocabulary for Partner-native asynchronous subagents (P3).

This module holds only value types, constants, naming helpers and the error
taxonomy.  Persistence lives in :mod:`partner.subagents.store`, orchestration in
:mod:`partner.subagents.manager`, execution seams in
:mod:`partner.subagents.runner`.

Design boundaries (ADR 0120 §1.6):

* Subagents are **Partner-native**: the only execution seam is
  :class:`partner.subagents.runner.AgentLoopRunner`, which wraps the existing
  ``AgentLoop`` + ``SessionLog`` + ``ToolPipeline`` (read-only tools only).
  DSH / Codex / Claude Code / ACP are never used as subagent runtimes.
* The parent turn is never blocked: ``spawn`` returns immediately with a queued
  child; the parent only blocks if it explicitly calls ``wait_agent``.
* A completed child is **never silently accepted**: it enters
  ``waiting_parent_approval`` and an approval record is queued for the parent.
* High-risk results set ``requires_human``; a parent-role decision is refused
  and only a human-role decision can settle it.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional

# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

#: Every persisted status.  The HUD maps these to Chinese labels; see
#: ``SubagentTimeline.tsx`` and ``docs-local/evidence/.../subagents/REPORT.md``.
STATES = (
    "queued",                  # accepted, worker not started yet
    "running",                 # child turn executing
    "waiting",                 # paused by parent (resume -> running)
    "waiting_parent_approval", # result ready, parent/human decision pending
    "approved",                # parent approved the result (accepted, terminal)
    "rejected",                # parent rejected; may continue with feedback or close
    "interrupted",             # current turn stopped; may retry
    "cancelled",               # parent cancelled; terminal
    "failed",                  # runner failed; may retry
    "done",                    # explicitly closed (terminal for approved/rejected/...)
)

#: States that consume one of the shared ``max_active`` execution slots.
ACTIVE_STATES = frozenset({"queued", "running", "waiting"})

#: States from which ``wait_agent`` counts the child as "settled".
SETTLED_STATES = frozenset({
    "waiting_parent_approval", "approved", "rejected", "interrupted",
    "cancelled", "failed", "done",
})

#: States in which a new ``retry`` attempt may be started.  ``cancelled`` is a
#: terminal state (spawn a new child instead); ``rejected`` retries via
#: ``continue_child``/``retry`` with feedback.
RETRYABLE_STATES = frozenset({"failed", "interrupted", "rejected"})

#: States in which a child may be explicitly closed to ``done``.
CLOSABLE_STATES = frozenset({"approved", "rejected", "interrupted", "failed", "cancelled"})

#: States from which a parent may continue a child with feedback.
CONTINUABLE_STATES = frozenset({"rejected"})

#: Approval record statuses.
APPROVAL_STATES = ("pending", "approved", "rejected", "withdrawn")

#: Defaults (configurable through ``<workspace>/config/subagents.json`` or
#: constructor arguments / environment variables).
DEFAULT_MAX_DEPTH = 1
DEFAULT_MAX_ACTIVE = 8
DEFAULT_MAX_PROMPT_CHARS = 8000
DEFAULT_CHILD_MAX_STEPS = 12
DEFAULT_CHILD_MAX_TOKENS = 2048
DEFAULT_CHILD_TIMEOUT_SECONDS = 180.0

#: Tools a child may use.  Deliberately tiny: read-only local inspection only.
#: ``fs_write`` / ``shell_exec`` / ``computer_use`` / workflow tools are never
#: registered in the child registry, so a child cannot modify parent config,
#: approval policy, judges, ledgers, or the workspace.
READ_ONLY_TOOL_NAMES = ("fs_read", "fs_list")

#: Sensitive-looking keys redacted from audit detail / public views.
_SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)",
    re.IGNORECASE,
)

#: ``parent`` or ``parent/child`` or ``parent/child/grand`` -- one path segment
#: per tree level.  Segments are lowercase slugs starting with a letter/digit.
_NAME_SEGMENT = r"[a-z0-9][a-z0-9_-]{0,47}"
_NAME_RE = re.compile(rf"^{_NAME_SEGMENT}(/{_NAME_SEGMENT})*$")

_MAX_TEXT = 8000


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

ERR_VALIDATION = "ERR_SUBAGENT_VALIDATION"
ERR_NAME = "ERR_SUBAGENT_NAME"
ERR_NAME_EXISTS = "ERR_SUBAGENT_NAME_EXISTS"
ERR_MAX_DEPTH = "ERR_SUBAGENT_MAX_DEPTH"
ERR_MAX_ACTIVE = "ERR_SUBAGENT_MAX_ACTIVE"
ERR_NOT_FOUND = "ERR_SUBAGENT_NOT_FOUND"
ERR_STATE = "ERR_SUBAGENT_STATE"
ERR_APPROVAL_NOT_FOUND = "ERR_APPROVAL_NOT_FOUND"
ERR_APPROVAL_STATE = "ERR_APPROVAL_STATE"
ERR_HUMAN_APPROVAL_REQUIRED = "ERR_HUMAN_APPROVAL_REQUIRED"
ERR_RUNNER = "ERR_SUBAGENT_RUNNER"

#: HTTP status for each error code (used by ``partner.web.subagent_api``).
ERROR_HTTP_STATUS: Dict[str, int] = {
    ERR_VALIDATION: 400,
    ERR_NAME: 400,
    ERR_RUNNER: 500,
    ERR_NOT_FOUND: 404,
    ERR_APPROVAL_NOT_FOUND: 404,
    ERR_NAME_EXISTS: 409,
    ERR_MAX_DEPTH: 409,
    ERR_MAX_ACTIVE: 409,
    ERR_STATE: 409,
    ERR_APPROVAL_STATE: 409,
    ERR_HUMAN_APPROVAL_REQUIRED: 409,
}


class SubagentError(RuntimeError):
    """Base error carrying a stable machine-readable ``code``."""

    code = ERR_VALIDATION

    def __init__(self, message: str = "", *, code: Optional[str] = None) -> None:
        super().__init__(message or code or "subagent error")
        if code:
            self.code = code

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": str(self)}


class SubagentNotFound(SubagentError):
    code = ERR_NOT_FOUND


class SubagentNameError(SubagentError):
    code = ERR_NAME


class SubagentLimitError(SubagentError):
    code = ERR_MAX_ACTIVE


class SubagentStateError(SubagentError):
    code = ERR_STATE


class ApprovalNotFound(SubagentError):
    code = ERR_APPROVAL_NOT_FOUND


class ApprovalStateError(SubagentError):
    code = ERR_APPROVAL_STATE


class HumanApprovalRequired(SubagentError):
    """A parent-role decision tried to settle a human-gated high-risk result."""

    code = ERR_HUMAN_APPROVAL_REQUIRED


class SubagentInterrupted(BaseException):
    """Raised inside a runner to stop the current turn immediately.

    Inherits ``BaseException`` on purpose: ``AgentLoop`` catches ``Exception``
    around the whole turn, and an interrupt must escape that catch instead of
    being recorded as an ordinary error.  The manager treats the run as
    ``interrupted`` and ignores any partial result.
    """

    code = "ERR_SUBAGENT_INTERRUPTED"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass
class SubagentConfig:
    """Limits for one manager.  Defaults are safe for the single desktop user."""

    max_depth: int = DEFAULT_MAX_DEPTH
    max_active: int = DEFAULT_MAX_ACTIVE
    max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS
    child_max_steps: int = DEFAULT_CHILD_MAX_STEPS
    child_max_tokens: int = DEFAULT_CHILD_MAX_TOKENS
    child_timeout_seconds: float = DEFAULT_CHILD_TIMEOUT_SECONDS
    wait_default_timeout: float = 30.0


def load_config(workspace: Any, *, overrides: Optional[Mapping[str, Any]] = None) -> SubagentConfig:
    """Read ``<workspace>/config/subagents.json`` + env, then apply overrides.

    Unknown keys are ignored; invalid values fall back to the default rather
    than silently changing capacity in a surprising direction.
    """
    data: Dict[str, Any] = {}
    path = Path(workspace).expanduser().resolve() / "config" / "subagents.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update(raw)
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        pass

    env_depth = os.environ.get("PARTNER_SUBAGENT_MAX_DEPTH", "").strip()
    env_active = os.environ.get("PARTNER_SUBAGENT_MAX_ACTIVE", "").strip()
    if env_depth:
        data["max_depth"] = env_depth
    if env_active:
        data["max_active"] = env_active
    if overrides:
        for key, value in overrides.items():
            if value is not None:
                data[key] = value

    cfg = SubagentConfig()

    def _int(key: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(data.get(key, default))
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, value))

    def _float(key: str, default: float, minimum: float, maximum: float) -> float:
        try:
            value = float(data.get(key, default))
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, value))

    cfg.max_depth = _int("max_depth", DEFAULT_MAX_DEPTH, 0, 4)
    cfg.max_active = _int("max_active", DEFAULT_MAX_ACTIVE, 1, 32)
    cfg.max_prompt_chars = _int("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS, 64, 200_000)
    cfg.child_max_steps = _int("child_max_steps", DEFAULT_CHILD_MAX_STEPS, 1, 32)
    cfg.child_max_tokens = _int("child_max_tokens", DEFAULT_CHILD_MAX_TOKENS, 64, 32_000)
    cfg.child_timeout_seconds = _float(
        "child_timeout_seconds", DEFAULT_CHILD_TIMEOUT_SECONDS, 1.0, 3600.0)
    cfg.wait_default_timeout = _float(
        "wait_default_timeout", 30.0, 0.0, 600.0)
    return cfg


# ---------------------------------------------------------------------------
# Naming / tree helpers
# ---------------------------------------------------------------------------

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, *, fallback: str = "task", max_length: int = 32) -> str:
    """Lowercase ASCII-ish slug for one tree segment."""
    raw = str(text or "").strip().lower()
    slug = _SLUG_RE.sub("-", raw).strip("-")
    if not slug:
        slug = fallback
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-") or fallback
    return slug


def validate_agent_name(name: str, *, allow_root: bool = True) -> str:
    """Validate a full tree name (``parent`` or ``parent/child``)."""
    value = str(name or "").strip()
    if not value or len(value) > 120 or not _NAME_RE.match(value):
        raise SubagentNameError(
            f"invalid subagent name {name!r}; use lowercase segments like 'parent' or "
            "'parent/child'"
        )
    if not allow_root and "/" not in value:
        raise SubagentNameError(f"expected a child name 'parent/child', got {name!r}")
    return value


def name_depth(name: str) -> int:
    """Tree depth of a full name: ``parent`` -> 0, ``parent/child`` -> 1."""
    return str(name or "").count("/")


def parent_of(name: str) -> str:
    return name.rsplit("/", 1)[0] if "/" in name else ""


def child_name(parent: str, segment: str) -> str:
    """Compose a child name from a parent name and one child segment."""
    return f"{parent}/{segment}"


def child_depth(parent: str, segment: str) -> int:
    return name_depth(child_name(parent, segment))


# ---------------------------------------------------------------------------
# Redaction / clipping (audit + public views never leak secrets or bloat)
# ---------------------------------------------------------------------------


def clip_text(value: Any, limit: int = _MAX_TEXT) -> str:
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 20)] + f"…(clipped, {len(text)} chars)"


def redact(value: Any, *, depth: int = 0, max_string: int = 1200) -> Any:
    """Redact secret-looking mapping keys and clip long strings."""
    if depth > 6:
        return "…"
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.search(str(key)):
                out[str(key)] = "***"
            else:
                out[str(key)] = redact(item, depth=depth + 1, max_string=max_string)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item, depth=depth + 1, max_string=max_string) for item in value]
    if isinstance(value, str):
        return clip_text(value, max_string)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return clip_text(repr(value), 200)


# ---------------------------------------------------------------------------
# Runner seam value types
# ---------------------------------------------------------------------------


@dataclass
class SubagentTask:
    """Everything a runner needs for one attempt; never shared with siblings."""

    subagent_id: str
    name: str
    parent: str
    title: str
    prompt: str
    attempt: int
    workspace: str
    child_session_id: str
    parent_session_id: str = ""
    parent_agent: str = ""
    feedback: list = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    max_steps: int = DEFAULT_CHILD_MAX_STEPS
    max_tokens: int = DEFAULT_CHILD_MAX_TOKENS
    timeout_seconds: float = DEFAULT_CHILD_TIMEOUT_SECONDS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subagent_id": self.subagent_id,
            "name": self.name,
            "parent": self.parent,
            "title": self.title,
            "attempt": self.attempt,
            "workspace": self.workspace,
            "child_session_id": self.child_session_id,
            "parent_session_id": self.parent_session_id,
            "parent_agent": self.parent_agent,
            "feedback": list(self.feedback or []),
            "metadata": dict(self.metadata or {}),
        }


@dataclass
class RunnerResult:
    """Normalized outcome of one child attempt."""

    status: str = "done"          # done | failed | interrupted
    text: str = ""
    error: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    steps: int = 0
    tool_calls: int = 0
    elapsed_seconds: float = 0.0
    cost: float = 0.0
    requires_human: bool = False
    risk: str = ""
    child_session_id: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


def normalize_runner_result(raw: Any, *, elapsed_hint: float = 0.0) -> RunnerResult:
    """Coerce whatever a runner returned into a :class:`RunnerResult`.

    Accepts a :class:`RunnerResult`, a mapping (the shape used by the legacy
    ``SubagentRunner``), a plain string, or ``None``.
    """
    if isinstance(raw, RunnerResult):
        result = raw
    elif isinstance(raw, Mapping):
        usage = raw.get("usage")
        metadata = raw.get("metadata")
        status = str(raw.get("status") or "done").strip().lower()
        result = RunnerResult(
            status=status,
            text=str(raw.get("text") or ""),
            error=str(raw.get("error") or ""),
            usage=dict(usage) if isinstance(usage, Mapping) else {},
            steps=int(raw.get("steps") or 0),
            tool_calls=int(raw.get("tool_calls") or 0),
            elapsed_seconds=float(raw.get("elapsed_seconds") or 0.0),
            cost=float(raw.get("cost") or 0.0),
            requires_human=bool(raw.get("requires_human")),
            risk=str(raw.get("risk") or ""),
            child_session_id=str(raw.get("child_session_id") or raw.get("session_id") or ""),
            metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
        )
    elif raw is None:
        result = RunnerResult(status="done", text="")
    else:
        result = RunnerResult(status="done", text=str(raw))

    # Normalize status vocabulary: legacy runners return "done" | "error" |
    # "max_steps"; subagent states use "failed" for non-done outcomes.
    if result.status in {"error", "failed", "max_steps", "timeout", "cancelled"}:
        result.status = "failed"
        if not result.error:
            result.error = "runner reported failure"
    elif result.status == "interrupted":
        result.status = "interrupted"
    elif result.status != "done":
        result.status = "failed"
        if not result.error:
            result.error = f"unknown runner status: {result.status}"
    if result.elapsed_seconds <= 0 and elapsed_hint > 0:
        result.elapsed_seconds = round(float(elapsed_hint), 3)
    return result


@dataclass
class ApprovalView:
    """Public, JSON-serializable approval record (also used by the HUD)."""

    approval_id: str
    subagent_id: str
    agent_name: str
    parent_session_id: str
    parent_agent: str
    kind: str
    status: str
    requires_human: bool
    reason: str
    result_text: str
    result_preview: str
    created_at: float
    decided_at: Optional[float] = None
    decided_by: str = ""
    decision_role: str = ""
    decision_reason: str = ""
    feedback: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "subagent_id": self.subagent_id,
            "agent_name": self.agent_name,
            "parent_session_id": self.parent_session_id,
            "parent_agent": self.parent_agent,
            "kind": self.kind,
            "status": self.status,
            "requires_human": self.requires_human,
            "reason": self.reason,
            "result_text": self.result_text,
            "result_preview": self.result_preview,
            "created_at": self.created_at,
            "decided_at": self.decided_at,
            "decided_by": self.decided_by,
            "decision_role": self.decision_role,
            "decision_reason": self.decision_reason,
            "feedback": self.feedback,
        }


def now_ts() -> float:
    return time.time()


def iso(ts: Any) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


__all__ = [
    "ACTIVE_STATES",
    "APPROVAL_STATES",
    "CLOSABLE_STATES",
    "CONTINUABLE_STATES",
    "DEFAULT_CHILD_MAX_STEPS",
    "DEFAULT_CHILD_TIMEOUT_SECONDS",
    "DEFAULT_MAX_ACTIVE",
    "DEFAULT_MAX_DEPTH",
    "DEFAULT_MAX_PROMPT_CHARS",
    "ERROR_HTTP_STATUS",
    "ERR_APPROVAL_NOT_FOUND",
    "ERR_APPROVAL_STATE",
    "ERR_HUMAN_APPROVAL_REQUIRED",
    "ERR_MAX_ACTIVE",
    "ERR_MAX_DEPTH",
    "ERR_NAME",
    "ERR_NAME_EXISTS",
    "ERR_NOT_FOUND",
    "ERR_RUNNER",
    "ERR_STATE",
    "ERR_VALIDATION",
    "READ_ONLY_TOOL_NAMES",
    "RETRYABLE_STATES",
    "SETTLED_STATES",
    "STATES",
    "ApprovalNotFound",
    "ApprovalStateError",
    "ApprovalView",
    "HumanApprovalRequired",
    "RunnerResult",
    "SubagentConfig",
    "SubagentError",
    "SubagentInterrupted",
    "SubagentLimitError",
    "SubagentNameError",
    "SubagentNotFound",
    "SubagentStateError",
    "SubagentTask",
    "child_depth",
    "child_name",
    "clip_text",
    "iso",
    "load_config",
    "name_depth",
    "normalize_runner_result",
    "now_ts",
    "parent_of",
    "redact",
    "slugify",
    "validate_agent_name",
]
