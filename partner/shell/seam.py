"""Shell capability seam (v1, spec: ``docs/spec/capability_seams.md``).

Tools never call ``subprocess`` directly; they ask a :class:`Shell` provider to
run a command line and receive a structured :class:`ShellResult`.  This keeps
policy (cwd containment, timeout, output clipping) in one replaceable place.

Providers:

* :class:`SubprocessShell` -- ``subprocess.run(shell=True)`` with timeout and
  workspace-contained cwd.
* :class:`NullShell` -- always denies (read-only / sandboxed deployments).
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

ERR_SHELL_DENIED = "ERR_SHELL_DENIED"
ERR_SHELL_NOT_FOUND = "ERR_SHELL_NOT_FOUND"
ERR_SHELL_IO = "ERR_SHELL_IO"


class ShellError(Exception):
    """A shell operation failed before producing a result."""

    def __init__(self, message: str, *, code: str = ERR_SHELL_IO) -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"


@dataclass
class ShellResult:
    """Structured outcome of one command line."""

    command: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    elapsed_ms: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (not self.timed_out) and self.returncode == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timed_out": self.timed_out,
        }


@runtime_checkable
class ShellPort(Protocol):
    """Structural contract every shell provider must satisfy."""

    def run(self, command: str, *, cwd: Any = None, timeout: float = 120.0) -> "ShellResult": ...


class Shell:
    """Base provider."""

    def __init__(self, workspace: str | Path | None = None) -> None:
        self.workspace = None if workspace is None else Path(workspace).resolve()

    def resolve_cwd(self, raw_cwd: Any) -> Path:
        """Resolve ``raw_cwd`` (workspace-relative) and keep it inside the workspace."""
        base = self.workspace or Path.cwd().resolve()
        if raw_cwd in (None, ""):
            return base
        if not isinstance(raw_cwd, (str, Path)):
            raise ShellError(f"invalid cwd: {raw_cwd!r}", code=ERR_SHELL_DENIED)
        try:
            candidate = Path(str(raw_cwd))
            resolved = candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ShellError(f"invalid cwd: {raw_cwd!r} ({exc})", code=ERR_SHELL_DENIED) from None
        if self.workspace is not None and resolved != self.workspace and not resolved.is_relative_to(self.workspace):
            raise ShellError(f"cwd outside workspace: {raw_cwd}", code=ERR_SHELL_DENIED)
        return resolved

    def run(self, command: str, *, cwd: Any = None, timeout: float = 120.0) -> ShellResult:
        raise NotImplementedError


class SubprocessShell(Shell):
    """Run command lines with ``/bin/sh`` (or platform equivalent)."""

    def run(self, command: str, *, cwd: Any = None, timeout: float = 120.0) -> ShellResult:
        if not isinstance(command, str) or not command.strip():
            raise ShellError("command must be a non-empty string", code=ERR_SHELL_IO)
        work_dir = self.resolve_cwd(cwd)
        if not work_dir.is_dir():
            raise ShellError(f"cwd is not a directory: {cwd}", code=ERR_SHELL_DENIED)
        started = time.monotonic()
        try:
            completed = subprocess.run(
                command,
                shell=True,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=float(timeout),
            )
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            return ShellResult(
                command=command,
                returncode=None,
                stdout=_as_text(exc.stdout),
                stderr=_as_text(exc.stderr),
                timed_out=True,
                elapsed_ms=elapsed_ms,
                meta={"timeout_seconds": float(timeout)},
            )
        except OSError as exc:
            raise ShellError(f"cannot run command: {exc}", code=ERR_SHELL_IO) from None
        elapsed_ms = (time.monotonic() - started) * 1000.0
        return ShellResult(
            command=command,
            returncode=int(completed.returncode),
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            timed_out=False,
            elapsed_ms=elapsed_ms,
        )


class NullShell(Shell):
    """A shell provider that denies every command (read-only deployments)."""

    def run(self, command: str, *, cwd: Any = None, timeout: float = 120.0) -> ShellResult:  # noqa: ARG002
        raise ShellError("shell execution is disabled", code=ERR_SHELL_DENIED)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def describe_shell(shell: Shell) -> dict[str, Any]:
    """Machine-readable description for the component/self-evolution catalog."""
    return {
        "provider": type(shell).__name__,
        "workspace": None if shell.workspace is None else str(shell.workspace),
        "enabled": not isinstance(shell, NullShell),
    }


__all__ = [
    "ERR_SHELL_DENIED",
    "ERR_SHELL_IO",
    "ERR_SHELL_NOT_FOUND",
    "NullShell",
    "Shell",
    "ShellError",
    "ShellResult",
    "SubprocessShell",
    "describe_shell",
]
