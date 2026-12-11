#!/usr/bin/env python3
"""Review public docs candidates queued by the feedback observer."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    parser.add_argument("--repo-root", default=str(ROOT))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    approve = sub.add_parser("approve")
    approve.add_argument("--docs-id", required=True)
    approve.add_argument("--actor", default="operator")
    approve.add_argument("--reason", default="")
    approve.add_argument("--commit", action="store_true")
    reject = sub.add_parser("reject")
    reject.add_argument("--docs-id", required=True)
    reject.add_argument("--actor", default="operator")
    reject.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    from partner.evolution.observer_docs import decide_queued_docs, list_queue

    if args.command == "list":
        print(json.dumps(list_queue(args.workspace), ensure_ascii=False, indent=2))
        return 0
    result = decide_queued_docs(
        args.workspace, args.repo_root, args.docs_id,
        decision=args.command, actor=args.actor, reason=args.reason,
        commit=bool(getattr(args, "commit", False)))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
