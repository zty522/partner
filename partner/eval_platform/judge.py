"""Optional LLM-judge seam.

Deterministic checks and replay are the primary evidence.  An LLM judge is a
**supplement only**: it is disabled by default, its result is stored under
``supplemental`` and never changes ``summary.ok`` or a gate decision.  This
module defines the seam only; it does not call any model provider itself, so
the evaluation base stays offline and reproducible.  Integrators may pass a
callable/object implementing :class:`Judge` to the runner.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence


@dataclass
class JudgeResult:
    available: bool
    ok: bool | None = None
    score: float | None = None
    reason: str = ""
    model: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    raw: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "ok": self.ok,
            "score": self.score,
            "reason": self.reason,
            "model": self.model,
            "usage": dict(self.usage),
            "supplemental": True,
        }


class Judge(Protocol):
    def evaluate(self, suite: Mapping[str, Any], checks: Sequence[Mapping[str, Any]]) -> JudgeResult:
        ...


class NullJudge:
    """Default judge: always unavailable; gate decisions ignore it."""

    def evaluate(self, suite: Mapping[str, Any], checks: Sequence[Mapping[str, Any]]) -> JudgeResult:
        return JudgeResult(available=False, reason="no judge configured (deterministic checks only)")


def run_supplemental_judge(
    judge: Judge | None,
    suite: Mapping[str, Any],
    checks: Sequence[Mapping[str, Any]],
    *,
    enabled: bool = False,
) -> dict[str, Any]:
    """Run the optional judge; failures are recorded and never fail the run."""
    if not enabled:
        return {"enabled": False, "available": False, "used": False,
                "reason": "judge disabled by suite config"}
    active = judge or NullJudge()
    try:
        result = active.evaluate(suite, checks)
    except Exception as exc:  # noqa: BLE001 - supplemental path must not break deterministic run
        return {"enabled": True, "available": False, "used": False,
                "reason": f"judge error: {type(exc).__name__}: {exc}"}
    payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)  # type: ignore[arg-type]
    payload.update({"enabled": True, "used": bool(payload.get("available"))})
    return payload


__all__ = ["Judge", "JudgeResult", "NullJudge", "run_supplemental_judge"]
