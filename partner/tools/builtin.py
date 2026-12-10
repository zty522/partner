"""First batch of built-in tools (spec §4).

Every tool is a synchronous implementation wrapped in a thin ``async def
execute`` so the pipeline can await it uniformly.  The bodies never enforce
policy (approval, timeouts, truncation live in the pipeline); they delegate
filesystem and shell work to the capability seams (:mod:`partner.fs`,
:mod:`partner.shell`) so a deployment can swap providers without touching the
tools.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from partner.fs import (
    ERR_FS_DENIED,
    ERR_FS_NOT_FOUND,
    FileSystem,
    FsError,
    WorkspaceFS,
)
from partner.shell import (
    ERR_SHELL_DENIED,
    NullShell,
    Shell,
    ShellError,
    SubprocessShell,
)

from .descriptor import ToolDescriptor
from .errors import (
    ERR_TOOL_DENIED,
    ERR_TOOL_INTERNAL,
    ERR_TOOL_TIMEOUT,
    ToolError,
)
from .pipeline import ToolCall, ToolResult

#: fs_read reads at most this many bytes (spec: "默认上限 256KB" / task: 255KB).
FS_READ_MAX_BYTES = 255 * 1024
#: shell_exec clips each captured stream to this many bytes.
SHELL_STREAM_MAX_BYTES = 32 * 1024
#: http_get clips the response body to this many bytes.
HTTP_BODY_MAX_BYTES = 64 * 1024
#: Response headers exposed to the model (a subset, never cookies).
HTTP_HEADER_SUBSET = (
    "content-type",
    "content-length",
    "content-encoding",
    "last-modified",
    "etag",
    "location",
    "server",
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _clip_text(text: str, max_bytes: int = SHELL_STREAM_MAX_BYTES) -> str:
    """Keep the head and tail of ``text`` within ``max_bytes`` UTF-8 bytes."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    marker = f"\n…[truncated {len(encoded)} bytes]…\n"
    marker_bytes = len(marker.encode("utf-8"))
    available = max(0, max_bytes - marker_bytes)
    head = encoded[: int(available * 0.6)].decode("utf-8", "ignore")
    tail = encoded[-int(available * 0.4):].decode("utf-8", "ignore") if available else ""
    return head + marker + tail


def _text_result(call: ToolCall, text: str, meta: dict[str, Any] | None = None) -> ToolResult:
    return ToolResult(
        call_id=call.call_id,
        name=call.name,
        ok=True,
        content=[{"type": "text", "text": text}],
        error=None,
        meta=dict(meta or {}),
    )


def _error_result(call: ToolCall, code: str, message: str) -> ToolResult:
    return ToolResult(
        call_id=call.call_id,
        name=call.name,
        ok=False,
        content=[],
        error=f"{code}: {message}" if message else code,
        meta={},
    )


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _fs_error(exc: FsError) -> ToolError:
    """Translate a seam error into a pipeline error (stable tool codes)."""
    if exc.code == ERR_FS_DENIED:
        return ToolError(ERR_TOOL_DENIED, exc.message)
    if exc.code == ERR_FS_NOT_FOUND:
        return ToolError(ERR_TOOL_INTERNAL, exc.message)
    return ToolError(ERR_TOOL_INTERNAL, exc.message)


def resolve_in_workspace(workspace: str | Any, raw_path: Any) -> "Path":
    """Resolve a tool argument path and require it to stay inside workspace.

    Kept as a module-level helper for backward compatibility; the containment
    logic itself lives in :class:`partner.fs.WorkspaceFS`.
    """
    from pathlib import Path  # local import keeps module import cheap

    try:
        return WorkspaceFS(workspace.root if isinstance(workspace, FileSystem) else workspace).resolve(raw_path)
    except FsError as exc:
        raise _fs_error(exc) from None
    except (OSError, RuntimeError, ValueError) as exc:  # pragma: no cover - defensive
        raise ToolError(ERR_TOOL_INTERNAL, f"invalid path argument: {raw_path!r} ({exc})") from None


# ---------------------------------------------------------------------------
# fs_read
# ---------------------------------------------------------------------------


class FsReadTool:
    """Read a UTF-8 text file inside the workspace (byte-capped, line-ranged)."""

    descriptor = ToolDescriptor(
        name="fs_read",
        description=(
            "Read a UTF-8 text file inside the workspace. Supports offset/limit "
            "line ranges and caps reads at 255KB."
        ),
        inputs={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative file path."},
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "0-based first line to return.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 2000,
                    "description": "Maximum number of lines to return.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="read",
        tags=("fs",),
    )

    def __init__(self, workspace: str | Any, *, fs: FileSystem | None = None) -> None:
        self.fs = fs if fs is not None else WorkspaceFS(workspace)
        self.workspace = self.fs.root

    def run(self, call: ToolCall) -> ToolResult:
        arguments = call.arguments
        try:
            raw, file_bytes, clipped = self.fs.read_bytes(
                arguments["path"], max_bytes=FS_READ_MAX_BYTES
            )
        except FsError as exc:
            raise _fs_error(exc) from None
        text = raw.decode("utf-8", "replace")
        lines = text.splitlines()
        offset = int(arguments.get("offset") or 0)
        limit = int(arguments.get("limit") or 2000)
        selected = lines[offset : offset + limit]
        body = "\n".join(selected)
        if clipped:
            body += f"\n…[truncated: file is {file_bytes} bytes, read first {FS_READ_MAX_BYTES}]"
        elif len(selected) < len(lines) - offset:
            body += f"\n…[truncated: showing lines {offset}..{offset + len(selected)} of {len(lines)}]"
        return _text_result(
            call,
            body,
            meta={
                "file_bytes": file_bytes,
                "lines_total": len(lines),
                "lines_returned": len(selected),
                "offset": offset,
            },
        )

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        return self.run(call)


# ---------------------------------------------------------------------------
# fs_write
# ---------------------------------------------------------------------------


class FsWriteTool:
    """Write a UTF-8 text file inside the workspace (approval required)."""

    descriptor = ToolDescriptor(
        name="fs_write",
        description=(
            "Write a UTF-8 text file inside the workspace, creating parent "
            "directories. Requires one-time approval."
        ),
        inputs={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative file path."},
                "content": {"type": "string", "description": "Full file content (UTF-8)."},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="write",
        requires_approval=True,
        tags=("fs",),
    )

    def __init__(self, workspace: str | Any, *, fs: FileSystem | None = None) -> None:
        self.fs = fs if fs is not None else WorkspaceFS(workspace)
        self.workspace = self.fs.root

    def run(self, call: ToolCall) -> ToolResult:
        arguments = call.arguments
        content = arguments["content"]
        if not isinstance(content, str):
            raise ToolError(ERR_TOOL_INTERNAL, "content must be a string")
        try:
            written = self.fs.write_text(arguments["path"], content)
        except FsError as exc:
            raise _fs_error(exc) from None
        label = self.fs.label(self.fs.resolve(arguments["path"]))
        return _text_result(
            call,
            f"wrote {written} bytes to {label}",
            meta={"bytes_written": written, "path": label},
        )

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        return self.run(call)


# ---------------------------------------------------------------------------
# fs_list
# ---------------------------------------------------------------------------


class FsListTool:
    """List one workspace directory (non-recursive, with size and mtime)."""

    descriptor = ToolDescriptor(
        name="fs_list",
        description=(
            "List one directory inside the workspace (non-recursive) as a JSON "
            "array of {name, type, size, mtime} entries."
        ),
        inputs={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Workspace-relative directory path (default '.').",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="read",
        tags=("fs",),
    )

    def __init__(self, workspace: str | Any, *, fs: FileSystem | None = None) -> None:
        self.fs = fs if fs is not None else WorkspaceFS(workspace)
        self.workspace = self.fs.root

    def run(self, call: ToolCall) -> ToolResult:
        raw_path = call.arguments.get("path") or "."
        try:
            entries = self.fs.list_dir(raw_path)
            directory = self.fs.resolve(raw_path)
        except FsError as exc:
            raise _fs_error(exc) from None
        return _text_result(
            call,
            json.dumps(entries, ensure_ascii=False),
            meta={"entries": len(entries), "path": self.fs.label(directory)},
        )

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        return self.run(call)


# ---------------------------------------------------------------------------
# shell_exec
# ---------------------------------------------------------------------------


class ShellExecTool:
    """Run a shell command with cwd inside the workspace (approval required)."""

    descriptor = ToolDescriptor(
        name="shell_exec",
        description=(
            "Execute a shell command with cwd defaulting to the workspace. "
            "stdout/stderr are clipped to 32KB each; times out at 120s. "
            "Requires one-time approval."
        ),
        inputs={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command line."},
                "cwd": {
                    "type": "string",
                    "description": "Workspace-relative working directory (default workspace root).",
                },
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 300,
                    "default": 120,
                    "description": "Command timeout in seconds.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        timeout_seconds=125,
        side_effects="execute",
        requires_approval=True,
        tags=("shell",),
    )

    def __init__(
        self,
        workspace: str | Any,
        *,
        shell: Shell | None = None,
        fs: FileSystem | None = None,
    ) -> None:
        self.fs = fs if fs is not None else WorkspaceFS(workspace)
        self.workspace = self.fs.root
        self.shell = shell if shell is not None else SubprocessShell(self.workspace)

    def run(self, call: ToolCall) -> ToolResult:
        arguments = call.arguments
        command = arguments["command"]
        timeout_seconds = float(arguments.get("timeout") or 120)
        cwd_argument = arguments.get("cwd")
        try:
            result = self.shell.run(command, cwd=cwd_argument, timeout=timeout_seconds)
        except ShellError as exc:
            code = ERR_TOOL_DENIED if exc.code == ERR_SHELL_DENIED else ERR_TOOL_INTERNAL
            raise ToolError(code, exc.message) from None
        if result.timed_out:
            payload = {
                "returncode": None,
                "stdout": _clip_text(result.stdout),
                "stderr": _clip_text(result.stderr),
            }
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                content=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                error=f"{ERR_TOOL_TIMEOUT}: {timeout_seconds:g}s",
                meta={"returncode": None, "timed_out": True},
            )
        payload = {
            "returncode": int(result.returncode),
            "stdout": _clip_text(result.stdout),
            "stderr": _clip_text(result.stderr),
        }
        ok = result.returncode == 0
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=ok,
            content=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            error=None if ok else f"command exited with code {result.returncode}",
            meta={"returncode": int(result.returncode), "timed_out": False},
        )

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        return self.run(call)


# ---------------------------------------------------------------------------
# http_get
# ---------------------------------------------------------------------------


class HttpGetTool:
    """HTTP(S) GET returning status, a header subset and the body prefix."""

    descriptor = ToolDescriptor(
        name="http_get",
        description=(
            "HTTP(S) GET a URL and return {status, headers, text}; only "
            "http/https schemes, body clipped to 64KB, 30s timeout."
        ),
        inputs={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Absolute http:// or https:// URL."},
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 60,
                    "default": 30,
                    "description": "Request timeout in seconds.",
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        timeout_seconds=65,
        side_effects="network",
        tags=("network",),
    )

    def __init__(self, workspace: str | Any | None = None) -> None:
        self.workspace = None if workspace is None else WorkspaceFS(workspace).root

    def run(self, call: ToolCall) -> ToolResult:
        arguments = call.arguments
        url = str(arguments["url"])
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ToolError(ERR_TOOL_DENIED, f"only http/https URLs are allowed: {url}")
        if not parsed.netloc:
            raise ToolError(ERR_TOOL_DENIED, f"URL has no host: {url}")
        timeout_seconds = float(arguments.get("timeout") or 30)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "partner-tool-pipeline/1.0", "Accept": "*/*"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                return self._response_result(call, response, response.status)
        except urllib.error.HTTPError as exc:
            # HTTP errors are still valid responses: expose status+body.
            try:
                return self._response_result(call, exc, exc.code)
            except Exception as inner:  # noqa: BLE001 - body may be unreadable
                raise ToolError(ERR_TOOL_INTERNAL, f"http error body unreadable: {inner}") from None
        except urllib.error.URLError as exc:
            raise ToolError(ERR_TOOL_INTERNAL, f"http request failed: {exc.reason}") from None
        except TimeoutError:
            raise ToolError(ERR_TOOL_TIMEOUT, f"{timeout_seconds:g}s") from None

    def _response_result(self, call: ToolCall, response: Any, status: int) -> ToolResult:
        raw = response.read(HTTP_BODY_MAX_BYTES + 1)
        clipped = len(raw) > HTTP_BODY_MAX_BYTES
        charset = "utf-8"
        headers: dict[str, str] = {}
        try:
            charset = response.headers.get_content_charset() or "utf-8"
            for key, value in response.headers.items():
                if str(key).lower() in HTTP_HEADER_SUBSET:
                    headers[str(key).lower()] = str(value)
        except Exception:  # noqa: BLE001 - headers are best-effort
            pass
        text = raw[:HTTP_BODY_MAX_BYTES].decode(charset, "replace")
        if clipped:
            text += f"\n…[truncated: body exceeds {HTTP_BODY_MAX_BYTES} bytes]"
        payload = {"status": int(status), "headers": headers, "text": text}
        ok = 200 <= int(status) < 400
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=ok,
            content=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            error=None if ok else f"HTTP status {status}",
            meta={"status": int(status), "body_truncated": clipped},
        )

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        return self.run(call)


# ---------------------------------------------------------------------------
# Registration helpers
# ---------------------------------------------------------------------------


def builtin_tools(
    workspace: str | Any,
    *,
    fs: FileSystem | None = None,
    shell: Shell | None = None,
    allow_workflow_run: bool = False,
) -> list[Any]:
    """Instantiate the first batch of built-in tools for ``workspace``.

    ``fs`` and ``shell`` let a deployment inject alternative providers; both
    default to the local workspace implementations.  ``allow_workflow_run`` is
    enabled for the main agent only: a subagent that could run a workflow would
    be able to spawn nested workflow/subagent trees recursively.
    """
    from .workflow_tools import WorkflowListTool, WorkflowRunTool

    shared_fs = fs if fs is not None else WorkspaceFS(workspace)
    shared_shell = shell if shell is not None else SubprocessShell(shared_fs.root)
    tools: list[Any] = [
        FsReadTool(shared_fs.root, fs=shared_fs),
        FsWriteTool(shared_fs.root, fs=shared_fs),
        FsListTool(shared_fs.root, fs=shared_fs),
        ShellExecTool(shared_fs.root, shell=shared_shell, fs=shared_fs),
        HttpGetTool(shared_fs.root),
        WorkflowListTool(shared_fs.root),
    ]
    if allow_workflow_run:
        tools.append(WorkflowRunTool(shared_fs.root))
    return tools


def register_builtin_tools(
    registry: Any,
    workspace: str | Any,
    *,
    fs: FileSystem | None = None,
    shell: Shell | None = None,
    allow_workflow_run: bool = False,
) -> list[Any]:
    """Register all built-in tools into ``registry`` and return them."""
    tools = builtin_tools(workspace, fs=fs, shell=shell,
                          allow_workflow_run=allow_workflow_run)
    for tool in tools:
        registry.register(tool)
    return tools


__all__ = [
    "FS_READ_MAX_BYTES",
    "HTTP_BODY_MAX_BYTES",
    "HTTP_HEADER_SUBSET",
    "SHELL_STREAM_MAX_BYTES",
    "FsListTool",
    "FsReadTool",
    "FsWriteTool",
    "HttpGetTool",
    "NullShell",
    "ShellExecTool",
    "builtin_tools",
    "register_builtin_tools",
    "resolve_in_workspace",
]
