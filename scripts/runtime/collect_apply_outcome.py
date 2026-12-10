#!/usr/bin/env python3
"""Detached business-outcome collector for an applied evolution candidate."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from partner.evolution.outcome_collector import DEFAULT_MESSAGE, collect_business_outcome  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--job-id", default="")
    parser.add_argument("--message", default=DEFAULT_MESSAGE)
    parser.add_argument("--wait-job-seconds", type=float, default=240.0)
    args = parser.parse_args()
    outcome = collect_business_outcome(
        args.workspace, args.candidate, job_id=args.job_id,
        message=args.message, wait_job_seconds=args.wait_job_seconds)
    print(json.dumps(outcome, ensure_ascii=False))
    return 0 if outcome.get("status") == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
