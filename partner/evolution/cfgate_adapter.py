"""Thin host adapter from partner to the independent ``cf-gate`` protocol.

The verdict logic lives in the standalone cf-gate package (``cf/verdict.py``),
never in partner.  This module only locates it, maps partner receipts into
arm receipts, and writes counterfactual labels into partner's existing ledger
and negative-knowledge stores.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Mapping

CFGATE_ROOT_ENV = "CFGATE_ROOT"


def find_cf_root() -> Path | None:
    candidates: list[Path] = []
    raw = os.environ.get(CFGATE_ROOT_ENV, "").strip()
    if raw:
        candidates.append(Path(raw).expanduser())
    candidates.append(Path.home() / "cf-gate")
    repo = Path(__file__).resolve().parents[2]
    candidates.extend([repo / "cf-gate", repo / "release" / "cf-gate"])
    for candidate in candidates:
        if (candidate / "cf" / "verdict.py").is_file():
            return candidate
    return None


def _load_verdict_module():
    root = find_cf_root()
    if root is None:
        return None
    text = str(root)
    if text not in sys.path:
        sys.path.insert(0, text)
    try:
        from cf import verdict as module  # type: ignore
    except Exception:  # noqa: BLE001 - missing/broken external package is data
        return None
    return module


def cf_available() -> bool:
    return _load_verdict_module() is not None


def evaluate_verdict(contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
    module = _load_verdict_module()
    if module is None:
        return {"verdict": "inconclusive", "reason": "cf-gate package unavailable", "effect": {},
                "dirty_arm": False, "dirty_arms": {}, "checks": {}}
    try:
        return dict(module.evaluate(contract, arm_results))
    except Exception as exc:  # noqa: BLE001 - gate failure must fail closed
        return {"verdict": "inconclusive", "reason": f"cf-gate evaluation error: {type(exc).__name__}: {exc}",
                "effect": {}, "dirty_arm": False, "dirty_arms": {}, "checks": {}}


def dirty_arm_details(contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
    module = _load_verdict_module()
    if module is None:
        return {}
    try:
        return dict(module.dirty_arm_details(contract, arm_results))
    except Exception:  # noqa: BLE001
        return {}


def validate_contract(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate via the independent cf-gate schema; fail closed when unavailable."""
    module = _load_verdict_module()
    if module is None:
        raise RuntimeError("cf-gate package unavailable")
    root = find_cf_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from cf.contract import require_valid  # type: ignore
    return require_valid(contract)


def contract_sha256(contract: Mapping[str, Any]) -> str:
    body = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _safe_id(value: Any) -> str:
    raw = "".join(ch if (ch.isalnum() or ch in "_.:-") else "-" for ch in str(value or "claim"))
    return raw.strip("-")[:80] or "claim"


def _issue_id(design: Mapping[str, Any]) -> str:
    issue = design.get("issue") if isinstance(design.get("issue"), Mapping) else {}
    return str(issue.get("id") or design.get("issue_id") or "claim")


def build_intervention_contract(design: Mapping[str, Any], expectations: list[Any] | None = None,
                                *, tests: Mapping[str, Any] | None = None,
                                replay: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the frozen pre-registered contract from a design and test plan."""

    design = design if isinstance(design, Mapping) else {}
    expectations = list(expectations or [])
    tests = tests if isinstance(tests, Mapping) else {}
    target_files = [str(item) for item in (design.get("target_files") or []) if str(item)]
    rival = design.get("rival") if isinstance(design.get("rival"), Mapping) else {}
    rival_scope = [str(item) for item in (
        rival.get("scope") or rival.get("target_files") or design.get("rival_scope") or []) if str(item)]
    change_scope = sorted(dict.fromkeys(target_files + rival_scope)) or target_files or ["partner/"]
    replay_cfg = dict(replay or (design.get("replay") if isinstance(design.get("replay"), Mapping) else {}))
    n = replay_cfg.get("n")
    if not isinstance(n, int) or n < 1:
        n = max(1, len(expectations))
    seed = replay_cfg.get("seed")
    if not isinstance(seed, int) or seed < 0:
        seed = 20261215
    epsilon = float(replay_cfg.get("epsilon", 0.05))
    min_effect = float(replay_cfg.get("min_effect", 0.05))
    claim_id = _safe_id(design.get("claim_id") or f"{_issue_id(design)}-claim")
    hypothesis = str(design.get("causal_hypothesis") or design.get("change_design") or "claim")[:2000]
    rival_hypothesis = str(rival.get("hypothesis") or "")[:2000]
    expected_direction = str(rival.get("expected_direction") or "lower").lower()
    if expected_direction not in {"lower", "higher"}:
        expected_direction = "lower"
    evidence_traces = [str(item) for item in (design.get("evidence_traces") or []) if str(item)]
    if not evidence_traces:
        # Trace refs point to the frozen tests / issue evidence when design has no explicit ids.
        evidence_traces = [str(item) for item in (tests.get("reproducer_names") or []) if str(item)] or [
            f"trace://{_issue_id(design)}/1"]
    contract = {
        "schema_version": 1,
        "claim_id": claim_id,
        "failure_class": str(design.get("failure_class") or _issue_id(design))[:160],
        "evidence_traces": evidence_traces[:80],
        "claim": {
            "name": str(design.get("claim_name") or "claim")[:160],
            "arm": "A",
            "hypothesis": hypothesis,
            "expected_direction": "lower",
        },
        "rival": {
            "name": str(rival.get("name") or "rival")[:160],
            "arm": "B",
            "hypothesis": rival_hypothesis,
            "expected_direction": expected_direction,
            "scope": rival_scope,
        },
        "metric": {"name": "failure_rate", "direction": "lower_is_better", "unit": "ratio"},
        "arms": {
            "A": {"role": "claim", "change": str(design.get("change_design") or hypothesis)[:1000],
                  "diff": "", "scope": target_files},
            "B": {"role": "rival", "change": rival_hypothesis or "rival hypothesis",
                  "diff": str(rival.get("diff") or ""), "scope": rival_scope},
            "C": {"role": "control", "change": "unchanged baseline", "diff": "", "scope": []},
        },
        "replay": {"seed": seed, "n": int(n), "epsilon": epsilon, "min_effect": min_effect,
                   "task_digest": str(replay_cfg.get("task_digest") or "")},
        "change_scope": change_scope,
        "cost": {"budget_seconds": float(replay_cfg.get("budget_seconds", 600.0)),
                 "max_model_calls": int(replay_cfg.get("max_model_calls", 12))},
        "notes": "Frozen before three-arm execution by partner autonomous_evolution.freeze; "
                 "verdict is computed by cf.verdict.evaluate and never stored here.",
    }
    return contract


def arm_result_from_receipt(receipt: Mapping[str, Any], arm: str, metric_name: str,
                            changed_files: list[str] | None = None) -> dict[str, Any]:
    """Map a partner isolated receipt to a cf-gate arm result."""

    receipt = receipt if isinstance(receipt, Mapping) else {}
    cases = receipt.get("cases") if isinstance(receipt.get("cases"), list) else []
    total = len(cases)
    passed = sum(1 for c in cases
                 if isinstance(c, Mapping) and not c.get("failed") and not c.get("error") and not c.get("skipped"))
    failed = total - passed
    metric_value = (failed / total) if total else None
    started = receipt.get("started_at")
    finished = receipt.get("finished_at")
    duration = None
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
        duration = round(float(finished) - float(started), 3)
    pytest_code = receipt.get("exit_code")
    # pytest returns 1 when selected tests fail: that is measurement data, not
    # a runner failure.  Exit codes >=2 (usage/collection/interrupt) stay invalid.
    runner_valid = bool(receipt.get("executed")) and total > 0 and pytest_code in (0, 1)
    return {
        "arm": arm,
        "executed": bool(receipt.get("executed")),
        "exit_code": 0 if runner_valid else pytest_code,
        "pytest_exit_code": pytest_code,
        "tests_total": total,
        "tests_selected": total,
        "tests_passed": passed,
        "samples": total,
        "metrics": {metric_name: metric_value} if metric_value is not None else {},
        "changed_files": sorted(str(p) for p in (changed_files or []) if str(p)),
        "dirty_arm": bool(receipt.get("dirty_arm")),
        "duration_seconds": duration,
        "model_calls": int(receipt.get("model_calls") or 0),
        "artifacts": list(receipt.get("artifacts") or []),
        "evidence_refs": [str(receipt.get("receipt_path") or "")] if receipt.get("receipt_path") else [],
        "timed_out": bool(receipt.get("timed_out")),
        "case_names": [str(c.get("name") or "") for c in cases if isinstance(c, Mapping)],
    }


def counterfactual_label(contract: Mapping[str, Any], arm_results: Mapping[str, Any],
                         verdict: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the lean JSONL-exportable label for one claim."""

    result = dict(verdict or evaluate_verdict(contract, arm_results))
    metric = contract.get("metric") if isinstance(contract.get("metric"), Mapping) else {}
    arms = {}
    for arm in ("A", "B", "C"):
        row = arm_results.get(arm) if isinstance(arm_results, Mapping) else {}
        if isinstance(row, Mapping):
            arms[arm] = {
                "metric": (row.get("metrics") or {}).get(str(metric.get("name") or "")),
                "tests_total": row.get("tests_total"),
                "tests_passed": row.get("tests_passed"),
                "duration_seconds": row.get("duration_seconds"),
                "model_calls": row.get("model_calls"),
                "changed_files": row.get("changed_files") or [],
            }
    return {
        "claim_id": str(contract.get("claim_id") or ""),
        "failure_class": str(contract.get("failure_class") or ""),
        "evidence_traces": list(contract.get("evidence_traces") or []),
        "claim": contract.get("claim") or {},
        "rival": contract.get("rival") or {},
        "metric": contract.get("metric") or {},
        "arms": arms,
        "verdict": str(result.get("verdict") or "inconclusive"),
        "reason": str(result.get("reason") or ""),
        "effect": result.get("effect") or {},
        "dirty_arm": bool(result.get("dirty_arm")),
        "dirty_arms": result.get("dirty_arms") or {},
        "contract_sha256": contract_sha256(contract),
        "cost": {"duration_seconds": sum(float(a.get("duration_seconds") or 0) for a in arms.values()),
                 "model_calls": sum(int(a.get("model_calls") or 0) for a in arms.values()),
                 "budget_seconds": (contract.get("cost") or {}).get("budget_seconds")},
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def record_counterfactual(workspace: str | Path, contract: Mapping[str, Any],
                          arm_results: Mapping[str, Any], *,
                          verdict: Mapping[str, Any] | None = None,
                          evidence_refs: list[str] | None = None) -> dict[str, Any]:
    """Append the label to the existing evolution ledger and negative knowledge."""

    label = counterfactual_label(contract, arm_results, verdict)
    label["evidence_refs"] = [str(item) for item in (evidence_refs or []) if str(item)]
    from partner.evolution.ledger import append_event

    record = append_event(
        workspace, event_type="evolution.counterfactual", subject_id=label["claim_id"],
        project_id="agent_self_evolution", actor="cf-gate",
        payload=label,
        evidence_refs=tuple(label.get("evidence_refs") or ()),
    )
    label["ledger_event_hash"] = record.get("event_hash", "")
    if label["verdict"] in {"refuted", "confounded", "inconclusive"}:
        row = {**label, "kind": "counterfactual", "negative": label["verdict"] != "confounded"}
        path = Path(workspace).expanduser() / "state/evolution/negative_knowledge.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return label


def export_labels_jsonl(workspace: str | Path, out: str | Path) -> int:
    """Export prior counterfactual labels from the ledger into a JSONL file."""

    from partner.evolution.ledger import read_events

    rows = [row for row in read_events(workspace, event_type_prefix="evolution.counterfactual")]
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for event in rows:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            handle.write(json.dumps({
                "claim_id": payload.get("claim_id"),
                "verdict": payload.get("verdict"),
                "effect": payload.get("effect"),
                "arms": payload.get("arms"),
                "cost": payload.get("cost"),
                "failure_class": payload.get("failure_class"),
                "contract_sha256": payload.get("contract_sha256"),
            }, ensure_ascii=False) + "\n")
    return len(rows)


__all__ = [
    "CFGATE_ROOT_ENV", "find_cf_root", "cf_available", "evaluate_verdict",
    "dirty_arm_details", "contract_sha256", "build_intervention_contract",
    "arm_result_from_receipt", "counterfactual_label", "record_counterfactual", "validate_contract",
    "export_labels_jsonl",
]
