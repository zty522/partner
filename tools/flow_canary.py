#!/usr/bin/env python3
"""CLI for the Event Flow candidate canary (installs the composer first)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from partner.boot.composer import install

    install(force=True)
    from partner.evolution.flow_canary import evaluate_flow_candidate

    parser = argparse.ArgumentParser(description="Event Flow candidate canary")
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--candidate", required=True, help="JSON file containing the flow document")
    parser.add_argument("--scenario", default="research_brief_papers")
    parser.add_argument("--workspace", required=True, help="workspace root for canary state")
    parser.add_argument("--config-source", default="")
    args = parser.parse_args(argv)
    document = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    receipt = evaluate_flow_candidate(
        args.repo_root, document, scenario_id=args.scenario,
        workspace_root=args.workspace, config_source=args.config_source or None)
    print(json.dumps(receipt, ensure_ascii=False, indent=2)[:8000])
    return 0 if receipt.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
