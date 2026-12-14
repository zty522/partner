"""Structured outcome contract gate.

Promotion is based on a frozen, machine-checkable prediction-vs-actual
contract, not on filenames that look like reports.  The contract names the
metric, prediction, criterion and an evidence artifact with its sha256; the
actual value is read from that artifact and hashed before comparison.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

_REQUIRED_KEYS = ("metric", "predicted", "criterion", "actual", "artifact")
_ALLOWED_OPS = {"gte", "lte", "gt", "lt", "eq", "in_range", "between"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _artifact_value(artifact: Any, value_path: str) -> tuple[Any, str]:
    """Read a JSON artifact and return the declared metric value."""

    if not isinstance(artifact, Mapping):
        return None, "artifact must be an object with path and sha256"
    raw_path = str(artifact.get("path") or "").strip()
    expected_sha = str(artifact.get("sha256") or "").strip().lower()
    if not raw_path or not expected_sha:
        return None, "artifact.path and artifact.sha256 are required"
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        return None, f"artifact not found: {raw_path}"
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        return None, f"artifact unreadable: {exc}"
    if digest != expected_sha:
        return None, "artifact sha256 mismatch"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"artifact is not valid JSON: {exc}"
    if value_path:
        current: Any = data
        for part in value_path.split("."):
            if not isinstance(current, Mapping) or part not in current:
                return None, f"value_path not found: {value_path}"
            current = current[part]
        return current, ""
    if isinstance(data, Mapping):
        for key in ("actual", "value", "metric_value"):
            if key in data:
                return data[key], ""
        return None, "artifact has no actual/value/metric_value"
    return data, ""


def _criterion_ok(actual: float, criterion: Mapping[str, Any],
                  contract: Mapping[str, Any]) -> tuple[bool, str]:
    op = str(criterion.get("op") or "").strip().lower()
    if op not in _ALLOWED_OPS:
        return False, f"unsupported criterion op: {op or 'missing'}"
    target = _number(criterion.get("target", criterion.get("value")))
    lo = _number(criterion.get("min"))
    hi = _number(criterion.get("max"))
    if op in {"gte", "lte", "gt", "lt", "eq"} and target is None:
        return False, f"criterion target required for {op}"
    if op in {"in_range", "between"} and (lo is None or hi is None):
        return False, "criterion min/max required for range"
    passed = {
        "gte": target is not None and actual >= target,
        "lte": target is not None and actual <= target,
        "gt": target is not None and actual > target,
        "lt": target is not None and actual < target,
        "eq": target is not None and abs(actual - target) <= 1e-9,
        "in_range": lo is not None and hi is not None and lo <= actual <= hi,
        "between": lo is not None and hi is not None and lo <= actual <= hi,
    }[op]
    if not passed:
        return False, f"actual {actual} does not satisfy {op} criterion"
    direction = str(contract.get("direction") or "").strip().lower()
    base = _number(contract.get("baseline"))
    if direction in {"increase", "decrease"}:
        if base is None:
            return False, "direction requires baseline numeric value"
        if direction == "increase" and not actual > base:
            return False, f"actual {actual} did not increase from baseline {base}"
        if direction == "decrease" and not actual < base:
            return False, f"actual {actual} did not decrease from baseline {base}"
    return True, ""


def outcome_gate(business_delta: Any, outcome_refs: list[str], *,
                 outcome_contract: Mapping[str, Any] | None = None,
                 workspace: str | Path | None = None) -> tuple[bool, str]:
    """Return (ok, reason) using a structured prediction-vs-actual contract.

    ``business_delta`` and ``outcome_refs`` remain accepted for source
    compatibility but can no longer make a candidate pass by themselves.
    """

    del business_delta, outcome_refs
    contract = outcome_contract if isinstance(outcome_contract, Mapping) else None
    if not contract:
        return False, ("outcome_based: missing structured outcome_contract"
                       " (metric/predicted/criterion/actual/artifact+sha256)")
    missing = [key for key in _REQUIRED_KEYS if key not in contract]
    if missing:
        return False, "outcome_based: outcome_contract missing fields: " + ", ".join(missing)
    metric = str(contract.get("metric") or "").strip()
    if not metric:
        return False, "outcome_based: outcome_contract.metric is empty"
    criterion = contract.get("criterion")
    if not isinstance(criterion, Mapping):
        return False, "outcome_based: outcome_contract.criterion must be an object"
    value_path = str(contract.get("value_path") or "").strip()
    artifact = dict(contract.get("artifact") or {})
    if workspace is not None and str(artifact.get("path") or "").strip():
        raw = Path(str(artifact["path"])).expanduser()
        if not raw.is_absolute():
            artifact["path"] = str(Path(workspace) / raw)
    artifact_actual, artifact_error = _artifact_value(artifact, value_path)
    if artifact_error:
        return False, "outcome_based: " + artifact_error
    actual = _number(artifact_actual)
    if actual is None:
        return False, "outcome_based: actual metric is not numeric"
    declared_actual = _number(contract.get("actual"))
    if declared_actual is None:
        return False, "outcome_based: outcome_contract.actual must be numeric"
    if abs(actual - declared_actual) > 1e-9:
        return False, (f"outcome_based: declared actual {declared_actual} does not match "
                       f"artifact actual {actual}")
    ok, reason = _criterion_ok(actual, criterion, contract)
    if not ok:
        return False, "outcome_based: " + reason
    predicted = contract.get("predicted")
    if _number(predicted) is None and not isinstance(predicted, Mapping):
        return False, "outcome_based: predicted must be a number or range object"
    return True, ""


def outcome_gate_for(comparison: dict[str, Any], business_delta: Any,
                     evidence_refs: list[str], *,
                     outcome_contract: Mapping[str, Any] | None = None,
                     workspace: str | Path | None = None) -> tuple[bool, str]:
    """Convenience wrapper for C3; contract is authoritative."""

    contract = outcome_contract
    if contract is None and isinstance(comparison, Mapping):
        contract = comparison.get("outcome_contract")
    return outcome_gate(business_delta, evidence_refs, outcome_contract=contract,
                        workspace=workspace)


def paired_metrics_gate(comparison: Mapping[str, Any] | None) -> tuple[bool, str]:
    """Promotion requires a same-task baseline/candidate comparison with held-out metrics."""

    comparison = comparison if isinstance(comparison, Mapping) else {}
    metrics = comparison.get("metrics")
    if not isinstance(metrics, Mapping):
        return False, "missing paired baseline/candidate metrics"
    baseline = metrics.get("baseline")
    candidate = metrics.get("candidate")
    if not isinstance(baseline, Mapping) or not isinstance(candidate, Mapping):
        return False, "paired metrics require both baseline and candidate"
    if not comparison.get("held_out_tests"):
        return False, "no held-out scenario recorded in comparison"
    try:
        b_total = int(baseline.get("held_out_total") or 0)
        a_total = int(candidate.get("held_out_total") or 0)
        b_pass = int(baseline.get("held_out_passed") or 0)
        a_pass = int(candidate.get("held_out_passed") or 0)
        b_cases = int(baseline.get("cases_total") or 0)
        a_cases = int(candidate.get("cases_total") or 0)
    except (TypeError, ValueError):
        return False, "paired metrics are not numeric"
    if b_total < 1 or a_total < 1 or b_total != a_total:
        return False, "held-out scenarios were not executed on both arms"
    if b_cases < 1 or a_cases < 1:
        return False, "baseline/candidate case counts missing"
    if a_pass < b_pass:
        return False, f"candidate held-out pass {a_pass}/{a_total} regressed from {b_pass}/{b_total}"
    return True, ""


__all__ = ["outcome_gate", "outcome_gate_for", "paired_metrics_gate"]
