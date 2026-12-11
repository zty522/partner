#!/usr/bin/env python3
"""One closed-loop flow evolution attempt: evidence -> proposal -> canary -> apply.

This is the operator/self-evolution entry that proves the loop end-to-end:
1. profile recent run logs for the flow;
2. propose a bounded data-only flow change (drop highest-latency removable node);
3. run the behavioural canary for every scenario of that flow (baseline vs candidate);
4. only if the canary promotes, apply the flow candidate (with the same canary
   receipt), commit and record hash-linked evolution events.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    parser.add_argument("--profile-workspace", default="",
                        help="workspace whose run logs provide node-latency evidence")
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--flow", default="research_brief")
    parser.add_argument("--node", default="", help="explicit node to drop (default: evidence)")
    parser.add_argument("--operations", default="",
                        help="JSON file with a list of flow operations (multi-node edit)")
    parser.add_argument("--design", action="store_true",
                        help="ask the model for multi-node candidates instead of the heuristic")
    parser.add_argument("--design-count", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--apply", action="store_true", help="apply if canary promotes")
    parser.add_argument("--out-dir", default="")
    args = parser.parse_args(argv)

    from partner.boot.composer import install

    install(force=True)
    from partner.evolution.flow_canary import evaluate_flow_candidate, scenarios_for_flow
    from partner.evolution.flow_designer import propose_candidates
    from partner.evolution.flow_proposals import (collect_proposal_evidence,
                                                   propose_flow_with_operations,
                                                   propose_for_flow)
    from partner.evolution.production_apply import apply_flow_candidate
    from partner.governance.evolution_events import append_evolution_event

    workspace = Path(args.workspace).expanduser().resolve()
    repo_root = Path(args.repo_root).expanduser().resolve()
    out_root = Path(args.out_dir).expanduser() if args.out_dir else (
        workspace / "state" / "evolution" / "flow_loop")
    out_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    attempt_path = out_root / f"{args.flow}-{stamp}.json"

    profile_workspace = Path(args.profile_workspace).expanduser() if args.profile_workspace else workspace
    if args.design:
        designed = propose_candidates(repo_root, profile_workspace, args.flow,
                                      count=max(1, int(args.design_count)))
        if not designed.get("ok") or not designed.get("candidates"):
            raise SystemExit("flow designer produced no valid candidate: "
                             + str(designed.get("error") or designed.get("rejected"))[:500])
        proposal = designed["candidates"][0]
    elif args.operations:
        operations = json.loads(Path(args.operations).read_text(encoding="utf-8"))
        if not isinstance(operations, list):
            raise SystemExit("--operations must contain a JSON list")
        evidence = collect_proposal_evidence(repo_root, profile_workspace, args.flow)
        proposal = propose_flow_with_operations(
            repo_root, args.flow, operations, evidence=evidence,
            rationale=f"multi-operation edit from {args.operations}")
    else:
        proposal = propose_for_flow(repo_root, profile_workspace, args.flow, node_id=args.node)
    candidate_id = f"cand_flow_loop_{stamp}"
    proposal["candidate_id"] = candidate_id
    scenario_ids = scenarios_for_flow(args.flow)
    canary = evaluate_flow_candidate(
        repo_root, proposal["flow_document"],
        scenario_ids=scenario_ids or None,
        workspace_root=workspace,
        config_source=workspace,
        attempts=max(1, int(args.attempts)),
    )
    record = {"proposal": proposal, "canary": canary, "scenario_ids": scenario_ids,
              "applied": None}
    append_evolution_event(
        str(workspace), "candidate/proposed",
        subject_id=candidate_id,
        project_id="agent_self_evolution",
        payload={"flow_name": args.flow,
                 "from_version": proposal.get("from_version"),
                 "to_version": proposal.get("to_version"),
                 "removed_nodes": proposal.get("removed_nodes"),
                 "evidence": proposal.get("evidence"),
                 "canary_decision": canary.get("decision")},
        idempotency_key=f"flow-loop-propose:{candidate_id}",
    )
    if canary.get("decision") == "promoted" and args.apply:
        candidate = {
            "candidate_id": candidate_id,
            "artifact_type": "flow",
            "flow_document": proposal["flow_document"],
            "target_files": [
                f"partner/event_flows/definitions/{args.flow}__{proposal['to_version']}.json",
                "partner/event_flows/definitions/index.json",
            ],
            "causal_hypothesis": proposal.get("hypothesis"),
            "success_criteria": ["canary promotes", "benchmark fast passes"],
        }
        apply_receipt = apply_flow_candidate(
            str(workspace), candidate, repo_root=repo_root,
            canary_report=canary, benchmark_gate=True, canary_gate=True)
        record["apply"] = apply_receipt
        record["applied"] = bool(apply_receipt.get("applied")
                                 and not apply_receipt.get("rolled_back"))
        append_evolution_event(
            str(workspace),
            "flow/applied" if record["applied"] else "flow/rolled_back",
            subject_id=candidate_id,
            project_id="agent_self_evolution",
            payload={"flow_name": args.flow,
                     "from_version": proposal.get("from_version"),
                     "to_version": proposal.get("to_version"),
                     "applied": bool(apply_receipt.get("applied")),
                     "rolled_back": bool(apply_receipt.get("rolled_back")),
                     "production_effective": bool(apply_receipt.get("production_effective")),
                     "reason": str(apply_receipt.get("reason") or "")[:500],
                     "canary_decision": canary.get("decision")},
            idempotency_key=f"flow-loop-apply:{candidate_id}",
        )
    else:
        append_evolution_event(
            str(workspace), "flow/candidate_validated",
            subject_id=candidate_id,
            project_id="agent_self_evolution",
            payload={"flow_name": args.flow,
                     "from_version": proposal.get("from_version"),
                     "to_version": proposal.get("to_version"),
                     "canary_decision": canary.get("decision"),
                     "canary_ok": canary.get("ok"),
                     "candidate_seconds": canary.get("candidate_seconds"),
                     "baseline_seconds": canary.get("baseline_seconds")},
            idempotency_key=f"flow-loop-canary:{candidate_id}",
        )
    attempt_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "attempt": str(attempt_path),
        "candidate_id": candidate_id,
        "flow": args.flow,
        "removed_nodes": proposal.get("removed_nodes"),
        "from_version": proposal.get("from_version"),
        "to_version": proposal.get("to_version"),
        "scenarios": scenario_ids,
        "canary_decision": canary.get("decision"),
        "canary_ok": canary.get("ok"),
        "baseline_seconds": canary.get("baseline_seconds"),
        "candidate_seconds": canary.get("candidate_seconds"),
        "speedup_ratio": canary.get("speedup_ratio"),
        "applied": record["applied"],
        "apply_reason": str((record.get("apply") or {}).get("reason") or "")[:300],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if (record["applied"] or canary.get("decision") == "rejected") else 1


if __name__ == "__main__":
    raise SystemExit(main())
