"""Data contracts for the evaluation base (versioned suites, runs, gates).

Deterministic checks and replay are the primary evidence; an optional LLM
judge is only a supplemental seam and never required for a gate decision.
All records are plain JSON so runs can be exported, compared and archived.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

EVAL_SCHEMA_VERSION = "eval_platform/v1"
RUN_FORMAT = "partner.eval_platform.run/v1"
COMPARE_FORMAT = "partner.eval_platform.compare/v1"
GATE_FORMAT = "partner.eval_platform.gate/v1"
REPORT_FORMAT = "partner.eval_platform.report/v1"
EVIDENCE_FORMAT = "partner.eval_platform.evidence/v1"

SUITE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")
CHECK_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,80}$")
CHECK_KINDS = ("deterministic", "replay")
SEVERITIES = ("critical", "error", "warning", "info")

#: Gate verdicts / CI exit codes.
GATE_PASS = "pass"
GATE_FAIL = "fail"
GATE_ERROR = "error"
EXIT_GATE_PASS = 0
EXIT_GATE_FAIL = 1
EXIT_GATE_ERROR = 2


def now_ts() -> float:
    return time.time()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class SuiteValidationError(ValueError):
    """Suite definition failed validation."""


def validate_suite(suite: Mapping[str, Any]) -> list[str]:
    """Return a list of validation problems (empty when valid)."""
    problems: list[str] = []
    if not isinstance(suite, Mapping):
        return ["suite must be a JSON object"]
    version = suite.get("suite_version", suite.get("version"))
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        problems.append("suite_version must be a positive integer")
    suite_id = suite.get("suite_id")
    if not isinstance(suite_id, str) or not SUITE_ID_RE.match(suite_id or ""):
        problems.append("suite_id must match ^[a-z][a-z0-9_]{2,48}$")
    if not isinstance(suite.get("title"), str) or not suite.get("title"):
        problems.append("title is required")
    checks = suite.get("checks")
    if not isinstance(checks, list) or not checks:
        problems.append("checks must be a non-empty list")
        return problems
    seen: set[str] = set()
    for idx, check in enumerate(checks):
        where = f"checks[{idx}]"
        if not isinstance(check, Mapping):
            problems.append(f"{where}: must be an object")
            continue
        cid = check.get("check_id")
        if not isinstance(cid, str) or not CHECK_ID_RE.match(cid or ""):
            problems.append(f"{where}: check_id invalid")
        elif cid in seen:
            problems.append(f"{where}: duplicate check_id {cid}")
        else:
            seen.add(cid)
        kind = check.get("kind", "deterministic")
        if kind not in CHECK_KINDS:
            problems.append(f"{where}: kind must be one of {CHECK_KINDS}")
        if not isinstance(check.get("impl"), str) or not check.get("impl"):
            problems.append(f"{where}: impl is required")
        if not isinstance(check.get("description"), str):
            problems.append(f"{where}: description is required")
        severity = check.get("severity", "error")
        if severity not in SEVERITIES:
            problems.append(f"{where}: severity must be one of {SEVERITIES}")
        weight = check.get("weight", 1.0)
        if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight <= 0:
            problems.append(f"{where}: weight must be a positive number")
        params = check.get("params", {})
        if not isinstance(params, Mapping):
            problems.append(f"{where}: params must be an object")
    gate = suite.get("gate") if isinstance(suite.get("gate"), Mapping) else {}
    for key in ("min_pass_rate", "max_failures", "max_duration_ms", "max_cost_usd", "max_regressions"):
        if key in gate and not isinstance(gate[key], (int, float)):
            problems.append(f"gate.{key} must be numeric")
    return problems


def suite_digest(suite: Mapping[str, Any]) -> str:
    """Stable digest of the suite contract (metadata keys are ignored)."""
    body = {
        k: v for k, v in suite.items()
        if not str(k).startswith("_") and k not in {"registered_at", "source"}
    }
    return sha256_json(body)


def suite_version_of(suite: Mapping[str, Any]) -> int:
    return int(suite.get("suite_version", suite.get("version", 1)))


def suite_checks_digest(suite: Mapping[str, Any]) -> str:
    """Digest of check implementations + params (ignores prose changes)."""
    checks = [
        {
            "check_id": c.get("check_id"), "impl": c.get("impl"), "kind": c.get("kind", "deterministic"),
            "params": c.get("params", {}), "severity": c.get("severity", "error"),
            "weight": c.get("weight", 1.0),
        }
        for c in (suite.get("checks") or [])
    ]
    return sha256_json(checks)


@dataclass
class CheckResult:
    check_id: str
    impl: str
    kind: str
    ok: bool
    duration_ms: float = 0.0
    detail: Any = None
    detail_digest: str = ""
    error: str = ""
    severity: str = "error"
    weight: float = 1.0
    supplemental: bool = False

    def to_dict(self) -> dict[str, Any]:
        out = {
            "check_id": self.check_id,
            "impl": self.impl,
            "kind": self.kind,
            "ok": self.ok,
            "duration_ms": round(self.duration_ms, 3),
            "detail": self.detail,
            "detail_digest": self.detail_digest,
            "error": self.error,
            "severity": self.severity,
            "weight": self.weight,
        }
        if self.supplemental:
            out["supplemental"] = True
        return out


@dataclass
class RunResult:
    run_id: str
    suite_id: str
    suite_version: int
    suite_digest: str
    checks_digest: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    cost: dict[str, Any] = field(default_factory=dict)
    trace: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = ""
    finished_at: str = ""
    seed: int = 0
    config: dict[str, Any] = field(default_factory=dict)
    supplemental: dict[str, Any] = field(default_factory=dict)
    schema_version: str = EVAL_SCHEMA_VERSION
    format: str = RUN_FORMAT
    result_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "format": self.format,
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "suite_id": self.suite_id,
            "suite_version": self.suite_version,
            "suite_digest": self.suite_digest,
            "checks_digest": self.checks_digest,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "duration_ms": round(self.duration_ms, 3),
            "seed": self.seed,
            "config": self.config,
            "summary": self.summary,
            "cost": self.cost,
            "checks": self.checks,
            "supplemental": self.supplemental,
            "trace": self.trace,
        }
        payload["result_sha256"] = sha256_json({
            k: payload[k] for k in (
                "suite_id", "suite_version", "suite_digest", "checks_digest",
                "summary", "cost", "checks", "created_at", "seed", "config",
            )
        })
        return payload


def compute_summary(checks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate check outcomes; supplemental checks never affect pass/fail."""
    primary = [c for c in checks if not c.get("supplemental")]
    total = len(primary)
    passed = sum(1 for c in primary if c.get("ok"))
    failed = total - passed
    weighted_total = sum(float(c.get("weight") or 1.0) for c in primary)
    weighted_passed = sum(float(c.get("weight") or 1.0) for c in primary if c.get("ok"))
    by_severity: dict[str, dict[str, int]] = {}
    for check in primary:
        sev = str(check.get("severity") or "error")
        bucket = by_severity.setdefault(sev, {"total": 0, "passed": 0, "failed": 0})
        bucket["total"] += 1
        bucket["passed" if check.get("ok") else "failed"] += 1
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": round(passed / total, 6) if total else 0.0,
        "weighted_score": round(weighted_passed / weighted_total, 6) if weighted_total else 0.0,
        "by_severity": by_severity,
        "supplemental": {
            "total": len(checks) - total,
            "passed": sum(1 for c in checks if c.get("supplemental") and c.get("ok")),
        },
        "ok": failed == 0 and total > 0,
    }


def checks_digest_of(checks: Sequence[Mapping[str, Any]]) -> str:
    """Outcome digest: ids + ok + detail digests + errors (timings excluded)."""
    rows = [
        {
            "check_id": c.get("check_id"),
            "ok": bool(c.get("ok")),
            "detail_digest": c.get("detail_digest") or "",
            "error": c.get("error") or "",
            "supplemental": bool(c.get("supplemental")),
        }
        for c in checks
    ]
    return sha256_json(rows)


__all__ = [
    "CHECK_ID_RE",
    "CHECK_KINDS",
    "COMPARE_FORMAT",
    "EVAL_SCHEMA_VERSION",
    "EVIDENCE_FORMAT",
    "EXIT_GATE_ERROR",
    "EXIT_GATE_FAIL",
    "EXIT_GATE_PASS",
    "GATE_FAIL",
    "GATE_FORMAT",
    "GATE_PASS",
    "REPORT_FORMAT",
    "RUN_FORMAT",
    "CheckResult",
    "RunResult",
    "SuiteValidationError",
    "canonical_json",
    "checks_digest_of",
    "compute_summary",
    "now_iso",
    "now_ts",
    "sha256_json",
    "suite_checks_digest",
    "suite_digest",
    "suite_version_of",
    "validate_suite",
]
