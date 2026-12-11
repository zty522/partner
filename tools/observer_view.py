#!/usr/bin/env python3
"""View what the background feedback observer has recorded/reviewed."""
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
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    from partner.evolution.feedback_observer import observer_feed

    print(json.dumps(observer_feed(args.workspace, limit=max(1, args.limit)),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
