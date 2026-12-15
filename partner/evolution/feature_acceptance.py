"""Behavior/interaction acceptance checks for user-visible feature candidates.

A build plus the repository's existing tests only proves that nothing broke.
For a requested user-visible feature the candidate must also pass checks that
were frozen before the candidate existed and that fail on the baseline.  This
module is pure and deterministic so both the gate and tests use the same logic.
"""
from __future__ import annotations

from typing import Any, Mapping


def _checks(plan: Mapping[str, Any] | None, freeze: Mapping[str, Any] | None) -> list[dict]:
    for source in (freeze or {}, plan or {}):
        value = source.get("feature_acceptance") if isinstance(source, Mapping) else None
        if isinstance(value, Mapping):
            rows = value.get("checks")
            if isinstance(rows, list):
                return [dict(row) for row in rows if isinstance(row, Mapping)]
    return []


def _case_map(result: Any) -> dict[str, dict]:
    rows = result.get("cases") if isinstance(result, Mapping) else None
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict] = {}
    for row in rows:
        if isinstance(row, Mapping) and row.get("name"):
            out[str(row["name"])] = dict(row)
    return out


def _passed(case: Mapping[str, Any] | None) -> bool:
    return bool(case) and not case.get("failed") and not case.get("error") and not case.get("skipped")


def evaluate_feature_acceptance(plan: Mapping[str, Any] | None,
                                freeze: Mapping[str, Any] | None,
                                before: Mapping[str, Any] | None,
                                after: Mapping[str, Any] | None) -> dict[str, Any]:
    """Require every frozen behavior check to fail on baseline and pass on candidate."""

    checks = _checks(plan, freeze)
    if not checks:
        return {"verified": False, "checks": [],
                "reason": "no executable behavior acceptance checks were frozen; "
                          "build/existing tests alone cannot verify a user-visible feature"}
    before_cases = _case_map(before)
    after_cases = _case_map(after)
    results: list[dict[str, Any]] = []
    ok = True
    for check in checks:
        name = str(check.get("test_name") or "")
        if not name:
            ok = False
            results.append({"check": check, "status": "unmet",
                            "reason": "acceptance check has no test_name"})
            continue
        b = before_cases.get(name)
        a = after_cases.get(name)
        baseline_ran = b is not None
        candidate_ran = a is not None
        baseline_failed = bool(b and b.get("failed") and not b.get("error") and not b.get("skipped"))
        candidate_passed = _passed(a)
        passed = bool(baseline_ran and candidate_ran and baseline_failed and candidate_passed)
        ok = ok and passed
        results.append({
            "test_name": name,
            "description": str(check.get("description") or ""),
            "baseline_ran": baseline_ran,
            "baseline_failed": baseline_failed,
            "candidate_ran": candidate_ran,
            "candidate_passed": candidate_passed,
            "status": "met" if passed else "unmet",
        })
    reason = "" if ok else (
        "behavior acceptance did not show baseline-fail -> candidate-pass for all frozen checks")
    return {"verified": ok, "checks": results, "reason": reason}


def feature_acceptance_contract(design: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize the design-supplied Vitest acceptance contract."""

    raw = design.get("feature_acceptance") if isinstance(design, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    code = str(raw.get("test_code") or "").strip()
    rows = raw.get("checks")
    if not code or not isinstance(rows, list) or not rows:
        return None
    import re
    parsed_titles = [match.group(2) for match in re.finditer(
        r"\bit\(\s*(['\"`])(.*?)\1", code, flags=re.S)]
    checks: list[dict[str, str]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        check_id = str(row.get("id") or "").strip()
        description = str(row.get("description") or "").strip()
        if not (check_id and description):
            continue
        title = str(row.get("test_title") or "").strip()
        if not title and index < len(parsed_titles):
            title = parsed_titles[index].strip()
        if not title:
            return None
        safe_id = re.sub(r"\W+", "_", check_id).strip("_") or "check"
        checks.append({"id": check_id, "description": description,
                       "test_title": title,
                       "test_name": "test_feature_" + safe_id})
    if not checks:
        return None
    return {"test_code": code,
            "test_file": str(raw.get("test_file") or "src/test/feature_acceptance.test.tsx"),
            "checks": checks}


__all__ = ["evaluate_feature_acceptance", "feature_acceptance_contract"]
