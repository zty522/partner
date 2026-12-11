#!/usr/bin/env python3
"""Model-design N flow candidates -> multi-candidate canary search -> optional apply.

Quality-first ranking: only candidates with a promoted canary decision (all
scenario quality checks pass, no quality regression, no slowdown) are eligible;
rank by quality score, then speedup, then absolute runtime.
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
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--flow", default="research_brief")
    parser.add_argument("--design-count", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--scenarios", default="",
                        help="comma-separated scenario ids (default: all for the flow)")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--profile-workspace", default="")
    args = parser.parse_args(argv)

    from partner.boot.composer import install

    install(force=True)
    from partner.evolution.flow_canary import scenarios_for_flow
    from partner.evolution.flow_designer import propose_candidates
    from partner.evolution.flow_search import evaluate_flow_candidates
    from partner.evolution.production_apply import apply_flow_candidate
    from partner.governance.evolution_events import append_evolution_event

    workspace = Path(args.workspace).expanduser().resolve()
    repo_root = Path(args.repo_root).expanduser().resolve()
    scenario_ids = ([value.strip() for value in args.scenarios.split(",") if value.strip()]
                    or scenarios_for_flow(args.flow))
    if not scenario_ids:
        raise SystemExit(f"no canary scenario for flow {args.flow!r}")
    designed = propose_candidates(repo_root, workspace, args.flow,
                                  count=max(1, int(args.design_count)))
    if not designed.get("ok"):
        print(json.dumps({"ok": False, "error": designed.get("error"),
                          "rejected": designed.get("rejected")}, ensure_ascii=False, indent=2))
        return 1
    documents = [item["flow_document"] for item in designed["candidates"]]
    search = evaluate_flow_candidates(
        repo_root, documents, scenario_ids=scenario_ids,
        workspace_root=workspace, config_source=workspace,
        attempts=max(1, int(args.attempts)))
    append_evolution_event(
        str(workspace), "flow/candidates_searched",
        subject_id=search["search_id"], project_id="agent_self_evolution",
        payload={"flow_name": args.flow, "scenario_ids": scenario_ids,
                 "candidates": search.get("candidates"),
                 "selected_index": search.get("selected_index"),
                 "decision": search.get("decision"),
                 "ranking": search.get("ranking")},
        idempotency_key=f"flow-search:{search['search_id']}")
    applied = None
    selected_index = search.get("selected_index")
    if args.apply and search.get("ok") and isinstance(selected_index, int):
        selected = designed["candidates"][selected_index]
        candidate_id = f"cand_search_{search['search_id']}_{selected_index}"
        selected_receipt = search["candidates"][selected_index]["receipt"]
        applied = apply_flow_candidate(
            str(workspace),
            {"candidate_id": candidate_id, "artifact_type": "flow",
             "flow_document": selected["flow_document"],
             "target_files": [
                 f"partner/event_flows/definitions/{args.flow}__{selected['to_version']}.json",
                 "partner/event_flows/definitions/index.json"],
             "causal_hypothesis": selected.get("hypothesis"),
             "success_criteria": ["canary all quality checks", "no quality regression"]},
            repo_root=repo_root, canary_report=selected_receipt,
            benchmark_gate=True, canary_gate=True)
        append_evolution_event(
            str(workspace),
            "flow/applied" if applied.get("applied") else "flow/rolled_back",
            subject_id=candidate_id, project_id="agent_self_evolution",
            payload={"flow_name": args.flow, "to_version": selected.get("to_version"),
                     "applied": bool(applied.get("applied")),
                     "rolled_back": bool(applied.get("rolled_back")),
                     "reason": str(applied.get("reason") or "")[:400],
                     "search_id": search["search_id"]},
            idempotency_key=f"flow-search-apply:{candidate_id}")
    print(json.dumps({
        "search": search.get("search_id"), "decision": search.get("decision"),
        "selected_index": selected_index, "ranking": search.get("ranking"),
        "applied": bool((applied or {}).get("applied")),
        "apply_reason": str((applied or {}).get("reason") or "")[:300],
        "designer_rejected": designed.get("rejected"),
    }, ensure_ascii=False, indent=2))
    return 0 if search.get("ok") or search.get("decision") == "rejected" else 1


if __name__ == "__main__":
    raise SystemExit(main())
