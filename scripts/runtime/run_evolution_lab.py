#!/usr/bin/env python3
"""Run one explicit self-evolution lab experiment.

Normal web turns never start the evolution pipeline.  This script is the
operator-facing entry for a lab run; it enqueues one internal ``self_evolution``
Job that goes through the isolated candidate workflow and stops at
promote/reject evidence.

Usage:
    python scripts/runtime/run_evolution_lab.py --workspace ~/partner_workspace \
        --reason "routing misclassifies local reads" --hypothesis "..." \
        --target-files partner/events/project.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# A script run by path puts scripts/runtime on sys.path; put the repository root
# there too so `partner` imports work without an external PYTHONPATH.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Start one explicit self-evolution lab run.")
    parser.add_argument("--workspace", default=str(Path("~/partner_workspace").expanduser()))
    parser.add_argument("--reason", default="manual lab run")
    parser.add_argument("--aspect", default="iteration")
    parser.add_argument("--hypothesis", default="")
    parser.add_argument("--improvement-focus", default="")
    parser.add_argument("--rollback", default="")
    parser.add_argument("--risk", default="")
    parser.add_argument("--target-files", nargs="*", default=[])
    parser.add_argument("--evidence", nargs="*", default=[])
    parser.add_argument("--workflow-file", default="",
                        help="workflow JSON document to evaluate as a candidate artifact")
    parser.add_argument("--no-auto-business-outcome", dest="auto_business_outcome",
                        action="store_false", default=True,
                        help="skip the detached post-apply business turn collector")
    parser.add_argument("--business-message", default="",
                        help="user message used by the post-apply business outcome turn")
    parser.add_argument("--run-workflow-isolated", action="store_true",
                        help="execute a validated workflow candidate inside a repo snapshot (real step execution)")
    parser.add_argument("--apply-production", action="store_true",
                        help="after a promoted decision, apply the patch to the production repo, run tests and revert on failure")
    parser.add_argument("--business-delta", action="store_true",
                        help="operator confirms a downstream business delta (C3 outcome gate)")
    parser.add_argument("--outcome-evidence", nargs="*", default=[],
                        help="downstream outcome artifacts proving the business delta (paths)")
    parser.add_argument("--contract", default="", help="evidence-gate pre-registered contract (YAML/JSON); runs A/B/C directly")
    parser.add_argument("--rival-patch-file", default="", help="unified diff for the rival (B) arm")
    parser.add_argument("--control", action="store_true", help="explicitly include unchanged control arm C")
    parser.add_argument("--arms", nargs="*", default=[], help="arms to run; contract mode requires A B C")
    parser.add_argument("--patch-file", default="",
                        help="unified diff to hand to the isolated evaluator (real evidence)")
    parser.add_argument("--reproducer-test", action="append", default=[],
                        help="existing pytest path that fails before the patch (repeatable)")
    parser.add_argument("--regression-test", action="append", default=[],
                        help="existing pytest path that must keep passing (repeatable)")
    parser.add_argument("--instance-id", default="self_evolution")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # (2026-12-09) Operator entry must boot the composition root first, exactly
    # like the web/executor entry points: kernel ports (event definitions, flow
    # registry, eval runner) are unbound otherwise and the lab cannot start.
    from partner.boot.composer import ensure_installed

    ensure_installed()
    from partner.evolution.lab import start_lab

    workflow_document = None
    if str(args.workflow_file or "").strip():
        import json as _json

        from partner.orchestration.workflow import Workflow, WorkflowError

        try:
            raw_doc = _json.loads(Path(args.workflow_file).expanduser().read_text(encoding="utf-8"))
            workflow_document = Workflow.from_dict(raw_doc).to_dict()
            problems = Workflow.from_dict(raw_doc).validate()
            if problems:
                print("invalid workflow candidate: " + "; ".join(problems), file=sys.stderr)
                return 2
        except (OSError, ValueError, WorkflowError) as exc:
            print(f"cannot read workflow candidate: {exc}", file=sys.stderr)
            return 2

    contract_doc = None
    if str(args.contract or "").strip():
        import yaml as _yaml
        try:
            contract_doc = _yaml.safe_load(Path(args.contract).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"cannot read evidence-gate contract: {exc}", file=sys.stderr)
            return 2
        if not isinstance(contract_doc, dict):
            print("evidence-gate contract must be a mapping", file=sys.stderr)
            return 2
    result = start_lab(
        args.workspace,
        reason=args.reason,
        aspect=args.aspect,
        hypothesis=args.hypothesis,
        target_files=args.target_files,
        improvement_focus=args.improvement_focus,
        rollback=args.rollback,
        risk=args.risk,
        evidence=args.evidence,
        patch_file=args.patch_file,
        contract=contract_doc,
        rival_patch_file=args.rival_patch_file,
        control=bool(args.control),
        arms=args.arms,
        workflow_document=workflow_document,
        reproducer_tests=args.reproducer_test,
        regression_tests=args.regression_test,
        business_delta=bool(args.business_delta),
        apply_production=bool(args.apply_production),
        auto_business_outcome=bool(args.auto_business_outcome),
        business_message=str(args.business_message or ""),
        run_workflow_isolated=bool(args.run_workflow_isolated),
        outcome_evidence=args.outcome_evidence,
        instance_id=args.instance_id,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("started") else 2


if __name__ == "__main__":
    sys.exit(main())
