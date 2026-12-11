#!/usr/bin/env python3
"""Route consented user signals into change proposals (artifact/layer/risk)."""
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
    parser.add_argument("--model", action="store_true", help="use the model router")
    parser.add_argument("--min-count", type=int, default=2)
    args = parser.parse_args(argv)
    from partner.evolution.change_router import _default_model, route_pending

    report = route_pending(args.workspace, min_count=max(1, args.min_count),
                           model_call=_default_model if args.model else None,
                           model_assist=bool(args.model))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
