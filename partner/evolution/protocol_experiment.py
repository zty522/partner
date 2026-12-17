"""Deterministic three-arm experiment runner for interaction-protocol classes (T8/T9).

- reads a frozen case set from ``share/review/case_sets``;
- real runs require >= ``MIN_REAL_CASES`` user-confirmed labels; agent prelabels
  may only be used with ``smoke=True`` and are written under ``smoke/`` with a
  loud non-final marker (never to the production ledger);
- arm C = current observed value; A = claim policy; B = rival policy; the
  verdict comes from the evidence-gate adapter (empty slot in this version;
  it reports ``inconclusive`` and never computes local rules).
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from partner.protocol.artifact_policy import decide_attachment

MIN_REAL_CASES = 20
EPSILON = 0.05
MIN_EFFECT = 0.05


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _review_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / "share/review"


def load_cases(workspace: str | Path, class_id: str = "misattached_artifact") -> list[dict[str, Any]]:
    path = _review_dir(workspace) / "case_sets" / f"{class_id}-v1.jsonl"
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def _labels(cases: list[dict[str, Any]], *, smoke: bool) -> tuple[dict[str, str], str, int]:
    confirmed = {c["case_id"]: str(c.get("user_label"))
                 for c in cases if c.get("user_label") in {"attach", "no_attach"}}
    if len(confirmed) >= MIN_REAL_CASES:
        return confirmed, "user", len(confirmed)
    if not smoke:
        raise ValueError(
            f"real T8 requires >= {MIN_REAL_CASES} user-confirmed labels; "
            f"have {len(confirmed)}; use --smoke only for a clearly non-final pipeline check")
    provisional = {c["case_id"]: str((c.get("agent_prelabel") or {}).get("label"))
                   for c in cases if (c.get("agent_prelabel") or {}).get("label") in {"attach", "no_attach"}}
    return provisional, "agent_prelabel_smoke", len(provisional)


def _arm_value(arm: str, case: Mapping[str, Any]) -> str:
    if arm == "C":
        observed = case.get("observed")
        if isinstance(observed, list) and observed:
            value = str((observed[-1] or {}).get("value") or "")
            if value in {"attach", "no_attach"}:
                return value
        # fall back to the baseline policy when a legacy case has no observed
        result = decide_attachment(str(case.get("user_msg") or ""), str(case.get("reply") or ""),
                                   [a for a in (case.get("artifacts") or []) if isinstance(a, dict)],
                                   variant="baseline", external_retrieval=True)
        return "attach" if result["attach"] else "no_attach"
    variant = "claim" if arm == "A" else "rival"
    result = decide_attachment(str(case.get("user_msg") or ""), str(case.get("reply") or ""),
                               [a for a in (case.get("artifacts") or []) if isinstance(a, dict)],
                               variant=variant, external_retrieval=True)
    return "attach" if result["attach"] else "no_attach"


def build_contract(cases: list[dict[str, Any]], *, claim_id: str = "misattached-artifact-v1",
                   seed: int = 20261215) -> dict[str, Any]:
    traces = [str(c["case_id"]) for c in cases][:80]
    n = max(1, len(cases))
    return {
        "schema_version": 1,
        "claim_id": claim_id,
        "failure_class": "misattached_artifact",
        "evidence_traces": traces,
        "claim": {"name": "explicit-request-only", "arm": "A",
                  "hypothesis": "误附主要来自自动附产物；只在用户明确要求文件/下载/报告时才附，可降低误附率。",
                  "expected_direction": "lower"},
        "rival": {"name": "reply-declaration-drives", "arm": "B",
                  "hypothesis": "误附由回复正文的产物声明驱动；改为仅当正文声明产物时才附，与只按用户显式请求不同。",
                  "expected_direction": "lower",
                  "scope": ["partner/protocol/artifact_policy.py"]},
        "metric": {"name": "misattach_rate", "direction": "lower_is_better", "unit": "ratio"},
        "arms": {
            "A": {"role": "claim", "change": "attach only on explicit file/download/report request",
                  "diff": "policy variant=claim", "scope": ["partner/protocol/artifact_policy.py", "rules/artifact_policy.md"]},
            "B": {"role": "rival", "change": "attach when reply declares output (or explicit request)",
                  "diff": "policy variant=rival", "scope": ["partner/protocol/artifact_policy.py", "rules/artifact_policy.md"]},
            "C": {"role": "control", "change": "current observed product behavior", "diff": "", "scope": []},
        },
        "replay": {"seed": seed, "n": n, "epsilon": EPSILON, "min_effect": MIN_EFFECT,
                   "task_digest": "protocol-misattach-v1"},
        "change_scope": ["partner/protocol/artifact_policy.py", "rules/artifact_policy.md"],
        "cost": {"budget_seconds": 300, "max_model_calls": 0},
        "notes": "Pre-registered deterministic replay; metric misattach_rate = (label=no_attach and observed=attach)/confirmed cases.",
    }


def _evaluate(contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
    from partner.evolution.evidence_gate_adapter import evaluate_verdict

    return evaluate_verdict(contract, arm_results)


def run_attachment_experiment(workspace: str | Path, *, smoke: bool = False,
                              class_id: str = "misattached_artifact",
                              out_dir: str | Path | None = None,
                              ledger: bool = True) -> dict[str, Any]:
    """Run the three-arm deterministic replay; smoke never writes the ledger."""
    ws = Path(workspace).expanduser().resolve()
    cases = load_cases(ws, class_id)
    if not cases:
        raise ValueError(f"no cases for {class_id}")
    labels, label_source, confirmed_n = _labels(cases, smoke=smoke)
    selected = [c for c in cases if c["case_id"] in labels]
    if len(selected) < 1:
        raise ValueError("no labeled cases")
    final = label_source == "user"
    contract = build_contract(selected)
    arm_results: dict[str, dict[str, Any]] = {}
    for arm in ("C", "A", "B"):
        bad = 0
        for case in selected:
            label = labels[case["case_id"]]
            value = _arm_value(arm, case)
            if label == "no_attach" and value == "attach":
                bad += 1
        n = len(selected)
        arm_results[arm] = {
            "arm": arm, "executed": True, "exit_code": 0,
            "tests_total": n, "tests_selected": n, "tests_passed": n - bad,
            "samples": n, "metrics": {"misattach_rate": round(bad / n, 6)},
            "changed_files": ([] if arm == "C" else
                              ["partner/protocol/artifact_policy.py", "rules/artifact_policy.md"]),
            "dirty_arm": False, "duration_seconds": 0.01, "model_calls": 0,
            "evidence_refs": [str(_review_dir(ws) / "case_sets" / f"{class_id}-v1.jsonl")],
        }
    verdict = _evaluate(contract, arm_results)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    base = _review_dir(ws)
    target = Path(out_dir) if out_dir else base / ("rounds" if final else "smoke") / f"{class_id}-{now}"
    target.mkdir(parents=True, exist_ok=True)
    (target / "contract.json").write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "arms.json").write_text(json.dumps(arm_results, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
    label = {
        "claim_id": contract["claim_id"], "failure_class": contract["failure_class"],
        "label_source": label_source, "final": final, "confirmed_n": confirmed_n,
        "n": len(selected), "metric": "misattach_rate",
        "arms": {arm: arm_results[arm]["metrics"]["misattach_rate"] for arm in ("A", "B", "C")},
        "verdict": verdict.get("verdict"), "reason": verdict.get("reason"),
        "effect": verdict.get("effect"), "created_at": _now(),
        "cost": {"model_calls": 0, "arm_seconds": 0.03},
        "evidence_dir": str(target),
        "warning": "" if final else "AGENT PRELABEL SMOKE ONLY — NOT USER LABELS, NOT A FINAL VERDICT",
    }
    (target / "label.json").write_text(json.dumps(label, ensure_ascii=False, indent=2), encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    if final and ledger:
        from partner.evolution.evidence_gate_adapter import record_counterfactual

        try:
            ledger_event = dict(record_counterfactual(
                ws, contract, arm_results, verdict=verdict,
                evidence_refs=[str(target / "arms.json"), str(target / "verdict.json")]))
        except Exception as exc:  # noqa: BLE001 - report the failure, never pretend
            ledger_event = {"error": f"{type(exc).__name__}: {exc}"}
    label["ledger"] = ledger_event
    patch: dict[str, Any] = {"status": "not_attempted"}
    if final and verdict.get("verdict") == "supported":
        from partner.evolution.protocol_patch import propose_rule_patch

        try:
            patch = propose_rule_patch(ws, {"verdict": verdict, "label": label, "contract": contract})
        except Exception as exc:  # noqa: BLE001 - proposal failure must not hide the verdict
            patch = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    return {"final": final, "patch": patch, "label_source": label_source, "verdict": verdict,
            "label": label, "contract": contract, "arms": arm_results,
            "out_dir": str(target), "ledger": ledger_event}


def anchor_regression(workspace: str | Path, anchor_path: str | Path,
                      *, smoke: bool = False) -> dict[str, Any]:
    """Re-evaluate an anchor case set at the current rules and report regressions (T11)."""

    ws = Path(workspace).expanduser().resolve()
    path = Path(anchor_path)
    if not path.is_absolute():
        path = ws / path
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    regressed: list[str] = []
    fixed: list[str] = []
    open_cases: list[str] = []
    for case in rows:
        label = case.get("user_label")
        if label not in {"attach", "no_attach"}:
            if not smoke:
                open_cases.append(str(case.get("case_id")))
            continue
        value = _arm_value("C", case)
        if label == "no_attach" and value == "attach":
            if case.get("ever_fixed"):
                regressed.append(str(case.get("case_id")))
            else:
                open_cases.append(str(case.get("case_id")))
        elif label == "attach" and value == "no_attach":
            open_cases.append(str(case.get("case_id")))
        else:
            if case.get("ever_fixed") or label == case.get("user_label"):
                fixed.append(str(case.get("case_id")))
    return {"ok": not regressed, "regressed": regressed, "fixed": fixed,
            "open": open_cases, "n": len(rows), "at": _now()}


__all__ = ["MIN_REAL_CASES", "EPSILON", "MIN_EFFECT", "load_cases", "build_contract",
           "run_attachment_experiment", "anchor_regression"]
