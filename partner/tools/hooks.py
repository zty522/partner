"""Policy hooks for the tool pipeline (pre/post waterfalls).

Design rule (spec §1): the tool body only executes; policy lives here.  A
pre-hook is a waterfall step::

    async def hook(call, ctx, next) -> HookOutcome | None

Returning ``None`` is equivalent to ``await next()``.  Returning a
``HookOutcome`` decides the branch (``deny`` / ``ask`` / ``replace``); the
pipeline folds all decisions monotonically, so hooks can only tighten policy,
never loosen a deny into an allow.

Post-hooks may replace the result::

    async def hook(call, result, ctx, next) -> ToolResult | None

Two built-in policies ship today:

* :class:`ReadOnlyGuard` -- allowlist + side-effect based read-only policy.
* :class:`PathGuard`     -- deny any path/file-ish argument escaping the workspace.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Protocol, Union

from .pipeline import HookOutcome, ToolCall, ToolResult

logger = logging.getLogger(__name__)

NextPre = Callable[[], Awaitable[HookOutcome]]
NextPost = Callable[[], Awaitable[ToolResult]]


class PreHook(Protocol):
    """Waterfall step run before the tool body."""

    stage: str  # "pre"

    def __call__(
        self, call: ToolCall, ctx: dict[str, Any], next: NextPre
    ) -> Any:  # pragma: no cover - protocol
        ...


class PostHook(Protocol):
    """Waterfall step run after the tool body (may replace the result)."""

    stage: str  # "post"

    def __call__(
        self, call: ToolCall, result: ToolResult, ctx: dict[str, Any], next: NextPost
    ) -> Any:  # pragma: no cover - protocol
        ...


PathLike = Union[str, Path]  # runtime alias: must work on Python 3.9
_ALLOWED_SIDE_EFFECTS = frozenset({"none", "read", "write", "network", "execute"})


def _descriptor_from_ctx(ctx: dict[str, Any] | None) -> Any:
    """Find the ToolDescriptor in a pipeline context (fail-closed if absent)."""
    if not isinstance(ctx, dict):
        return None
    descriptor = ctx.get("descriptor")
    if descriptor is not None:
        return descriptor
    tool = ctx.get("tool")
    descriptor = getattr(tool, "descriptor", None)
    if descriptor is not None:
        return descriptor
    registry = ctx.get("registry")
    call = ctx.get("call")
    get = getattr(registry, "get", None)
    if callable(get) and call is not None:
        try:
            return get(getattr(call, "name", "")).descriptor
        except Exception:  # noqa: BLE001 - registry may not know the tool
            return None
    return None


# ---------------------------------------------------------------------------
# Read-only policy
# ---------------------------------------------------------------------------


class ReadOnlyGuard:
    """Deny tools outside the allowlist / with blocked side effects.

    Parameters
    ----------
    allowed_tools:
        ``None`` means "any registered tool"; otherwise a name allowlist.
    blocked_side_effects:
        Side effects refused by the policy.  Defaults to ``{"execute"}``.
    blocked_tools:
        Explicit name denylist, checked before the allowlist.
    """

    stage = "pre"

    def __init__(
        self,
        allowed_tools: Iterable[str] | None = None,
        *,
        blocked_side_effects: Iterable[str] = ("execute",),
        blocked_tools: Iterable[str] = (),
    ) -> None:
        blocked = frozenset(str(item) for item in blocked_side_effects)
        unknown = blocked - _ALLOWED_SIDE_EFFECTS
        if unknown:
            raise ValueError(f"unknown side_effects in policy: {sorted(unknown)}")
        self.allowed_tools = None if allowed_tools is None else frozenset(allowed_tools)
        self.blocked_side_effects = blocked
        self.blocked_tools = frozenset(blocked_tools)

    async def __call__(
        self, call: ToolCall, ctx: dict[str, Any], next: NextPre
    ) -> HookOutcome | None:
        name = getattr(call, "name", "")
        if name in self.blocked_tools:
            return HookOutcome("deny", f"tool blocked by policy: {name}")
        if self.allowed_tools is not None and name not in self.allowed_tools:
            return HookOutcome("deny", f"tool not in allowlist: {name}")
        descriptor = _descriptor_from_ctx(ctx)
        if descriptor is None:
            return HookOutcome("deny", f"descriptor unavailable for {name}")
        side_effects = getattr(descriptor, "side_effects", None)
        if side_effects in self.blocked_side_effects:
            return HookOutcome("deny", f"side_effects={side_effects} blocked by read-only policy")
        return None


# ---------------------------------------------------------------------------
# Path sandbox policy
# ---------------------------------------------------------------------------

#: Argument keys that carry a path: ``path``, ``file``, ``file_path``,
#: ``cwd``, ``source``, ``destination``, ... (matched case-insensitively).
_PATH_KEY_RE = re.compile(
    r"(^|_)(path|file|filename|filepath|dir|directory|cwd|root|source|src|destination|dst)($|_)",
    re.IGNORECASE,
)


def is_inside_workspace(workspace: PathLike, raw_path: Any) -> bool:
    """True when ``raw_path`` resolves to ``workspace`` or a descendant.

    Relative paths are resolved against the workspace; symlink escapes are
    caught because ``Path.resolve()`` follows links before the containment
    check.
    """
    try:
        root = Path(workspace).resolve()
        candidate = Path(str(raw_path))
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        return resolved == root or resolved.is_relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False


class PathGuard:
    """Pre-hook: deny any path/file-ish argument that escapes the workspace.

    The built-in ``fs_*`` tools repeat this check inside the tool body
    ("双保险"); the guard stops unknown/future tools before they run.
    """

    stage = "pre"

    def __init__(self, workspace: PathLike) -> None:
        self.workspace = Path(workspace).resolve()

    async def __call__(
        self, call: ToolCall, ctx: dict[str, Any], next: NextPre
    ) -> HookOutcome | None:
        for key, value in _iter_path_arguments(getattr(call, "arguments", {}) or {}):
            if not is_inside_workspace(self.workspace, value):
                return HookOutcome(
                    "deny",
                    f"path outside workspace: argument {key}={str(value)!r}",
                )
        return None


def _iter_path_arguments(arguments: dict[str, Any], depth: int = 0):
    """Yield ``(key, value)`` for string arguments whose key names a path."""
    if not isinstance(arguments, dict) or depth > 8:
        return
    for key, value in arguments.items():
        if isinstance(value, str) and _PATH_KEY_RE.search(str(key)):
            yield key, value
        elif isinstance(value, dict):
            for nested in _iter_path_arguments(value, depth + 1):
                yield nested


__all__ = [
    "PathGuard",
    "PostHook",
    "PreHook",
    "ReadOnlyGuard",
    "is_inside_workspace",
]
