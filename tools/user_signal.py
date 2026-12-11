#!/usr/bin/env python3
"""Record / inspect governed user signals (preference, need, gap, feedback)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from partner.evolution.user_signals import (aggregate_needs, list_signals,
                                                record_signal, summarize_preferences)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record")
    record.add_argument("--kind", required=True,
                        choices=["preference", "need", "capability_gap", "outcome_feedback"])
    record.add_argument("--summary", required=True)
    record.add_argument("--consent", default="none",
                        choices=["none", "improve", "personalize", "both"])
    record.add_argument("--privacy", default="private",
                        choices=["private", "workspace", "public_safe"])
    record.add_argument("--user-scope", default="workspace")
    record.add_argument("--need-key", default="")
    record.add_argument("--preference-key", default="")
    record.add_argument("--value", default="")
    sub.add_parser("list")
    sub.add_parser("aggregate")
    prefs = sub.add_parser("preferences")
    prefs.add_argument("--user-scope", default="")
    args = parser.parse_args(argv)
    if args.command == "record":
        metadata = {}
        if args.need_key:
            metadata["need_key"] = args.need_key
        if args.preference_key:
            metadata["preference_key"] = args.preference_key
            metadata["value"] = args.value
        result = record_signal(args.workspace, args.kind, args.summary,
                               consent=args.consent, privacy=args.privacy,
                               user_scope=args.user_scope, metadata=metadata)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if args.command == "list":
        print(json.dumps(list_signals(args.workspace), ensure_ascii=False, indent=2))
        return 0
    if args.command == "aggregate":
        print(json.dumps(aggregate_needs(args.workspace), ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(summarize_preferences(args.workspace, args.user_scope),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
