"""Direct three-arm (A claim / B rival / C control) cf-gate experiment runner.

This is the host side of cf-gate: it uses partner's existing isolated execution
runner to replay one frozen test batch three times, maps the receipts into the
generic arm shape, and delegates the verdict to the independent cf-gate package.
It does not implement verdict rules and does not mutate production.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from partner.evolution.cfgate_adapter import (
    arm_result_from_receipt, cf_available, evaluate_verdict, record_counterfactual,
    validate_contract as cf_validate_contract,
)
from partner.runtime import matched_execution as _mx


def _paths_from_patch(patch: str) -> list[str]:
    paths: list[str] = []
    for line in str(patch or "").splitlines():
        if line.startswith("+++ b/"):
            value = line[6:].strip()
            if value and value not in paths:
                paths.append(value)
    return sorted(paths)


def run_contract(workspace: str | Path, contract: Mapping[str, Any], *,
                 claim_patch: str, rival_patch: str,
                 trace_tests: list[str], regression_tests: list[str],
                 out_dir: str | Path | None = None,
                 timeout: int = 300, repo: str | Path | None = None) -> dict[str, Any]:
    """Run A/B/C on one frozen test batch and return the cf-gate label."""

    if not claim_patch or not rival_patch:
        raise ValueError("claim and rival patches are required for three-arm execution")
    if not trace_tests or not regression_tests:
        raise ValueError("trace_tests and regression_tests are required")
    if not cf_available():
        from partner.evolution.cfgate_adapter import cf_source

        reason = str((cf_source() or {}).get("reason") or "")
        raise RuntimeError(
            "cf-gate package unavailable (install cf-gate into this interpreter, set "
            f"PARTNER_CFGATE_ROOT/CFGATE_ROOT, or clone ~/cf-gate): {reason}"
        )
    cf_validate_contract(contract)  # F1: never run a contract cf-gate itself rejects
    candidate = {
        "unified_diff": claim_patch,
        "rival_unified_diff": rival_patch,
        "reproducer_tests": list(trace_tests),
        "regression_tests": list(regression_tests),
        "expectations": [{"test_name": name.split("::")[-1], "kind": "repair", "description": "replay trace"}
                         for name in trace_tests],
    }
    # Boot/composer installation belongs to the process entry point (web,
    # run_evolution_lab.py, tests); evolution must not import boot upward.
    try:
        isolated = _mx.isolate(workspace, candidate, repo=repo)
    except RuntimeError as exc:
        if 'storage providers are not installed' in str(exc):
            raise RuntimeError(
                'cf-gate experiment requires a booted Partner process '
                '(call partner.boot.composer.ensure_installed at the entry point)'
            ) from exc
        raise
    experiment_id = isolated["experiment_id"]
    c_receipt = _mx.execute(workspace, experiment_id, "baseline")
    a_receipt = _mx.execute(workspace, experiment_id, "candidate")
    b_receipt = _mx.execute(workspace, experiment_id, "rival")
    a_scope = _paths_from_patch(claim_patch)
    b_scope = _paths_from_patch(rival_patch)
    contract_copy = json.loads(json.dumps(contract))
    arms_spec = contract_copy.setdefault("arms", {})
    arms_spec.setdefault("A", {})["diff"] = claim_patch
    arms_spec.setdefault("B", {})["diff"] = rival_patch
    cf_validate_contract(contract_copy)
    arm_results = {
        "C": arm_result_from_receipt(c_receipt, "C", "failure_rate", []),
        "A": arm_result_from_receipt(a_receipt, "A", "failure_rate", a_scope),
        "B": arm_result_from_receipt(b_receipt, "B", "failure_rate", b_scope),
    }
    verdict = evaluate_verdict(contract_copy, arm_results)
    arm_refs = [str(c_receipt.get("receipt_path")), str(a_receipt.get("receipt_path")),
                str(b_receipt.get("receipt_path"))]
    label = record_counterfactual(str(workspace), contract_copy, arm_results, verdict=verdict,
                                  evidence_refs=arm_refs)
    target = Path(out_dir) if out_dir else Path(workspace) / "state/evolution/cfgate_runs" / str(contract.get("claim_id") or claim_id_fallback(contract))
    target.mkdir(parents=True, exist_ok=True)
    (target / "contract.json").write_text(json.dumps(contract_copy, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "arms.json").write_text(json.dumps({"C": c_receipt, "A": a_receipt, "B": b_receipt},
                                                  ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "verdict.json").write_text(json.dumps(label, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "claim_id": label.get("claim_id"), "verdict": label.get("verdict"),
        "effect": label.get("effect"), "label": label, "arms": arm_results,
        "receipts": {"C": c_receipt, "A": a_receipt, "B": b_receipt},
        "evidence_dir": str(target), "experiment_id": experiment_id,
    }


def claim_id_fallback(contract: Mapping[str, Any]) -> str:
    return "claim"


__all__ = ["run_contract"]
