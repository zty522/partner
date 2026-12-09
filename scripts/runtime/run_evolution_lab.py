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
    parser.add_argument("--instance-id", default="self_evolution")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from partner.evolution.lab import start_lab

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
        instance_id=args.instance_id,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("started") else 2


if __name__ == "__main__":
    sys.exit(main())
