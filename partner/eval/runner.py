"""Deterministic evaluation commands used by the promotion gate (step 5).

The evaluator runs *external* checks (pytest subsets, the architecture guard)
as subprocesses inside the repository and normalises their outcome into an
:class:`EvalResult`.  It knows nothing about candidates or decisions - that is
the gate's job - so the same runner can be reused for manual evaluation.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple, Union

DEFAULT_TIMEOUT_SECONDS = 900.0
OUTPUT_TAIL_CHARS = 4000

_PASSED_RE = re.compile(r"(\d+) passed")
_FAILED_RE = re.compile(r"(\d+) failed")
_ERROR_RE = re.compile(r"(\d+) errors?")

CommandRunner = Callable[..., Tuple[int, str, str]]


@dataclass(frozen=True)
class EvalSpec:
    """One named deterministic check."""

    name: str
    command: Tuple[str, ...]
    description: str = ""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


@dataclass
class EvalResult:
    """Normalised outcome of one check."""

    name: str
    ok: bool
    returncode: int = -1
    elapsed_seconds: float = 0.0
    summary: str = ""
    output_tail: str = ""
    error: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "returncode": self.returncode,
            "elapsed_seconds": self.elapsed_seconds,
            "summary": self.summary,
            "error": self.error,
            "metrics": dict(self.metrics),
            "output_tail": self.output_tail,
        }


def _run_command(
    command: Sequence[str],
    *,
    cwd: Union[str, Path],
    timeout: float,
) -> Tuple[int, str, str]:
    """Default subprocess runner: capture stdout+stderr as one string."""
    try:
        completed = subprocess.run(
            list(command),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=float(timeout),
        )
    except FileNotFoundError as exc:
        return 127, "", f"cannot start {command[0]!r}: {exc}"
    except subprocess.TimeoutExpired as exc:
        output = exc.output or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return 124, output, f"timed out after {timeout:g}s"
    output = (completed.stdout or "") + (completed.stderr or "")
    return int(completed.returncode), output, ""


def _last_count(pattern: re.Pattern[str], text: str) -> int:
    values = [int(match.group(1)) for match in pattern.finditer(text)]
    return values[-1] if values else 0


def parse_pytest_counts(output: str) -> Dict[str, int]:
    """Extract passed/failed/errors counters from pytest's summary line."""
    text = str(output or "")
    metrics: Dict[str, int] = {}
    passed = _last_count(_PASSED_RE, text)
    failed = _last_count(_FAILED_RE, text)
    errors = _last_count(_ERROR_RE, text)
    if passed:
        metrics["passed"] = passed
    if failed:
        metrics["failed"] = failed
    if errors:
        metrics["errors"] = errors
    return metrics


def _summary_line(output: str) -> str:
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    return lines[-1][:400] if lines else ""


def default_specs(python: str = "") -> Tuple[EvalSpec, ...]:
    """The three deterministic checks the promotion gate requires."""
    py = python or sys.executable
    return (
        EvalSpec(
            name="frozen_contracts",
            command=(py, "-m", "pytest", "tests/test_frozen_contracts.py", "-q"),
            description="Frozen flow/event/route contracts must not change.",
            timeout_seconds=300.0,
        ),
        EvalSpec(
            name="architecture",
            command=(py, "scripts/check_architecture.py"),
            description="Layer map, kernel upward budget and cycles stay within baseline.",
            timeout_seconds=300.0,
        ),
        EvalSpec(
            name="tests",
            command=(py, "-m", "pytest", "tests", "-q"),
            description="The full deterministic test suite must pass.",
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
        ),
    )


class EvalRunner:
    """Run :class:`EvalSpec` checks inside a repository workspace."""

    def __init__(
        self,
        workspace: Union[str, Path],
        *,
        python: str = "",
        runner: Optional[CommandRunner] = None,
        specs: Optional[Sequence[EvalSpec]] = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.python = python or sys.executable
        self._runner: CommandRunner = runner or _run_command
        self._specs: Tuple[EvalSpec, ...] = (
            tuple(specs) if specs is not None else default_specs(self.python)
        )

    def specs(self) -> Tuple[EvalSpec, ...]:
        return self._specs

    def spec(self, name: str) -> EvalSpec:
        for candidate in self._specs:
            if candidate.name == name:
                return candidate
        raise KeyError(f"unknown eval spec: {name}")

    def run(self, spec: EvalSpec) -> EvalResult:
        started = time.monotonic()
        try:
            returncode, output, error = self._runner(
                spec.command, cwd=str(self.workspace), timeout=spec.timeout_seconds
            )
        except Exception as exc:  # noqa: BLE001 - evaluator failures are data
            return EvalResult(
                name=spec.name,
                ok=False,
                elapsed_seconds=round(time.monotonic() - started, 3),
                error=f"{type(exc).__name__}: {exc}",
                summary="evaluator crashed",
            )
        elapsed = round(time.monotonic() - started, 3)
        ok = int(returncode) == 0
        metrics = parse_pytest_counts(output)
        return EvalResult(
            name=spec.name,
            ok=ok,
            returncode=int(returncode),
            elapsed_seconds=elapsed,
            summary=_summary_line(output) or ("ok" if ok else "failed"),
            output_tail=str(output or "")[-OUTPUT_TAIL_CHARS:],
            error=str(error or ""),
            metrics=metrics,
        )

    def run_named(self, name: str) -> EvalResult:
        return self.run(self.spec(name))

    def run_all(self, *, names: Optional[Sequence[str]] = None) -> list[EvalResult]:
        wanted = {str(item) for item in (names or [])}
        results = []
        for spec in self._specs:
            if wanted and spec.name not in wanted:
                continue
            results.append(self.run(spec))
        return results


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "EvalResult",
    "EvalRunner",
    "EvalSpec",
    "default_specs",
    "parse_pytest_counts",
]
