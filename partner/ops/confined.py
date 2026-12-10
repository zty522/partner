"""ConfinedArgv: argv-only execution with binary allowlist and path containment.

The tool shell seam allows a command string for legacy tools; confined callers
that need shell features must not use this module.  ``ConfinedArgv`` is for
untrusted-ish argv lists (benchmark probes, doctor commands): no shell, no
metacharacters, no workspace escape, bounded output and time.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

META_RE = re.compile(r"[;&|`$<>]")
DEFAULT_ALLOWED = frozenset({"python", "python3", "git", "pytest", "ls", "cat", "rg", "echo"})
DEFAULT_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "PYTHONPATH", "TMPDIR")


class ConfinedError(RuntimeError):
    pass


@dataclass
class ConfinedResult:
    argv: List[str]
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    elapsed_ms: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {"argv": list(self.argv), "returncode": self.returncode,
                "stdout": self.stdout, "stderr": self.stderr,
                "timed_out": self.timed_out, "elapsed_ms": self.elapsed_ms}


@dataclass
class ConfinedArgv:
    cwd: Path
    allowed: Iterable[str] = field(default_factory=lambda: DEFAULT_ALLOWED)

    def _allowed(self) -> frozenset[str]:
        return frozenset(str(item) for item in self.allowed)

    def validate(self, argv: List[str]) -> List[str]:
        if not isinstance(argv, (list, tuple)) or not argv:
            raise ConfinedError("argv must be a non-empty list")
        values = [str(item) for item in argv]
        binary = Path(values[0]).name
        if binary not in self._allowed():
            raise ConfinedError(f"binary not allowed: {binary!r}")
        if any(META_RE.search(value) or "\n" in value or "\r" in value for value in values):
            raise ConfinedError("shell metacharacters are not allowed in argv")
        for value in values:
            if value.startswith("-"):
                continue
            candidate = Path(value)
            if candidate.is_absolute():
                try:
                    candidate.resolve().relative_to(self.cwd.resolve())
                except ValueError:
                    raise ConfinedError(f"path escapes workspace: {value}") from None
        return values

    def run(self, argv: List[str], *, timeout: float = 30.0,
            max_output: int = 20000) -> ConfinedResult:
        values = self.validate(argv)
        env = {key: os.environ[key] for key in DEFAULT_ENV_KEYS if key in os.environ}
        started = time.monotonic()
        try:
            proc = subprocess.run(values, cwd=str(self.cwd), env=env,
                                  capture_output=True, text=True, timeout=float(timeout))
        except subprocess.TimeoutExpired as exc:
            return ConfinedResult(values, -1, str(exc.stdout or ""), str(exc.stderr or ""),
                                  timed_out=True,
                                  elapsed_ms=round((time.monotonic() - started) * 1000.0, 2))
        return ConfinedResult(values, proc.returncode,
                              (proc.stdout or "")[:max_output],
                              (proc.stderr or "")[:max_output],
                              elapsed_ms=round((time.monotonic() - started) * 1000.0, 2))


__all__ = ["ConfinedArgv", "ConfinedError", "ConfinedResult", "DEFAULT_ALLOWED"]
