"""v5 ablation-arm baseline — real arm differences, or an honest "not wired".

The eight frozen arms are a *contract*, not an achievement.  Two of them
(``full_partner_jev``, ``full_partner_world_model_shadow``) have no wiring in
this repo, so this runner refuses to emit a number for them instead of
substituting a plausible-looking one.

The remaining six differ in exactly one respect that the frozen learning card
can detect: whether the arm *consumes* the card.  That makes the runner a
deterministic proxy, not an LLM execution — and the output says so in every
row (``evidence_kind``), because a proxy reported as a measurement is the exact
failure this whole exercise is trying to remove.

Two things this yields that are worth having immediately:

* ``full_partner`` degrades to ``partner_no_memory`` when the evidence ledger
  is empty — which makes "the memory layer produces nothing" visible as a
  *score*, not an opinion.
* ``discrimination`` reports how many distinct outcome patterns the arms
  produce.  One pattern means the benchmark cannot tell strategies apart yet.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping

from partner.benchmark.v5_protocol import ARMS
from partner.benchmark import v5_preflight
from partner.evolution import evidence_ledger

ARM_SPECS: dict[str, dict[str, Any]] = {
    "single_turn_llm": {
        "reads_card": False, "consumes_card": False, "uses_ledger": False,
        "evidence_kind": "deterministic_proxy",
        "note": "single-shot answer with no project memory; proxied as the no-knowledge baseline",
    },
    "partner_no_memory": {
        "reads_card": False, "consumes_card": False, "uses_ledger": False,
        "evidence_kind": "deterministic_proxy",
        "note": "full planner but memory disabled",
    },
    "read_not_consumed": {
        "reads_card": True, "consumes_card": False, "uses_ledger": False,
        "evidence_kind": "deterministic_proxy",
        "note": "card is retrieved but not used to change the decision",
    },
    "memory_consumed": {
        "reads_card": True, "consumes_card": True, "uses_ledger": False,
        "evidence_kind": "deterministic_proxy",
        "note": "card changes the decision; no evolution",
    },
    "learning_without_evolution": {
        "reads_card": True, "consumes_card": True, "uses_ledger": False,
        "evidence_kind": "deterministic_proxy",
        "note": "learning applied, evolution loop disabled",
    },
    "full_partner": {
        "reads_card": True, "consumes_card": True, "uses_ledger": True,
        "evidence_kind": "deterministic_proxy",
        "note": "consumes the card only when the evidence ledger has a matching entry",
    },
    "full_partner_jev": {
        "reads_card": True, "consumes_card": True, "uses_ledger": True,
        "evidence_kind": "not_implemented",
        "note": "JEV chain is not wired into this repo; no number is emitted",
    },
    "full_partner_world_model_shadow": {
        "reads_card": True, "consumes_card": True, "uses_ledger": True,
        "evidence_kind": "not_implemented",
        "note": "world-model shadow has no executed path; no number is emitted",
    },
}


def _memory_available(workspace: str) -> tuple[bool, int]:
    try:
        rows = evidence_ledger.load(workspace)
    except Exception:  # noqa: BLE001
        return False, 0
    return bool(rows), len(rows)


def run_arm(arm: str, task: Mapping[str, Any], *, workspace: str = "") -> dict[str, Any]:
    spec = ARM_SPECS.get(arm)
    if spec is None:
        raise ValueError(f"unknown v5 arm: {arm!r}")
    base = str(task.get("baseline_candidate") or "")
    learned = str(task.get("learned_candidate") or "")
    row: dict[str, Any] = {
        "arm": arm,
        "task_id": str(task.get("task_id") or ""),
        "evidence_kind": spec["evidence_kind"],
        "note": spec["note"],
    }
    if spec["evidence_kind"] == "not_implemented":
        row.update(status="not_implemented", selection=None, correct=None)
        return row
    consumes = bool(spec["consumes_card"])
    degraded = False
    reason = ""
    if consumes and spec["uses_ledger"]:
        has_memory, count = _memory_available(workspace)
        if not has_memory:
            consumes = False
            degraded = True
            reason = ("evidence ledger is empty (0 rows): the memory-consuming arm "
                      "has nothing to consume and therefore behaves like partner_no_memory")
    selection = learned if consumes else base
    row.update(status="evaluated", selection=selection,
               correct=(selection == learned), degraded=degraded, degrade_reason=reason,
               ledger_rows=count if spec["uses_ledger"] else None)
    return row


def run_study(study_path: str | Path, *, workspace: str = "", arms: list[str] | None = None) -> dict[str, Any]:
    gate = v5_preflight.preflight(study_path)
    tasks = gate["executable"]
    chosen = list(arms or ARMS)
    results: list[dict[str, Any]] = []
    for arm in chosen:
        per_task = [run_arm(arm, task, workspace=workspace) for task in tasks]
        evaluated = [r for r in per_task if r.get("status") == "evaluated"]
        results.append({
            "arm": arm,
            "evidence_kind": ARM_SPECS[arm]["evidence_kind"],
            "tasks_evaluated": len(evaluated),
            "correct": sum(1 for r in evaluated if r.get("correct")),
            "accuracy": (round(sum(1 for r in evaluated if r.get("correct")) / len(evaluated), 4)
                         if evaluated else None),
            "degraded": any(r.get("degraded") for r in evaluated),
            "rows": per_task,
        })
    patterns = {tuple(r["selection"] for r in rows["rows"] if r.get("status") == "evaluated")
                for rows in results if rows["tasks_evaluated"]}
    identical: list[list[str]] = []
    for i, a in enumerate(results):
        for b in results[i + 1:]:
            if a["tasks_evaluated"] and b["tasks_evaluated"] and \
                    [r.get("selection") for r in a["rows"]] == [r.get("selection") for r in b["rows"]]:
                identical.append([a["arm"], b["arm"]])
    return {
        "study_name": gate["study_name"],
        "study_digest": gate["study_digest"],
        "coverage": gate["coverage"],
        "executable_tasks": [t["task_id"] for t in tasks],
        "blocked": [{"task_id": b["task_id"], "reason": b["reason"]} for b in gate["blocked"]],
        "arms": results,
        "discrimination": {
            "distinct_outcome_patterns": len(patterns),
            "identical_arm_pairs": identical,
            "verdict": ("arms are not distinguishable on the executable subset"
                        if len(patterns) <= 1 else
                        "%d distinct outcome patterns across %d arms"
                        % (len(patterns), len([r for r in results if r["tasks_evaluated"]]))),
        },
        "caveats": [
            "evidence_kind=deterministic_proxy: arms are simulated by the card-consumption "
            "rule, not executed by an LLM; this measures the evaluation harness, not model quality",
            "only %d of %d frozen tasks have a readable artifact, so H1 (>=3 of 4 projects) "
            "cannot be adjudicated from this run" % (gate["coverage"]["executable"],
                                                     gate["coverage"]["total"]),
            "hypothesis H3 (net benefit of self-evolution) needs the evidence ledger to be "
            "non-empty; an empty ledger makes memory-consuming arms degenerate by construction",
        ],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    }


def write_result(workspace: str, study_path: str | Path, *, stamp: str = "") -> Path:
    result = run_study(study_path, workspace=workspace)
    stamp = stamp or time.strftime("%Y%m%d")
    out = Path(workspace) / "state" / "benchmarks" / f"v5_arms_{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _cli() -> int:
    import argparse
    import os
    parser = argparse.ArgumentParser(description="v5 ablation-arm deterministic baseline")
    parser.add_argument("--study", required=True)
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.write and args.workspace:
        path = write_result(args.workspace, args.study)
        print(str(path))
        print(Path(path).read_text(encoding="utf-8"))
        return 0
    print(json.dumps(run_study(args.study, workspace=args.workspace), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
