#!/usr/bin/env python3
"""Offline fixture recorder (never runs in CI).

External-learning fixtures may be refreshed from reviewed public sources.  The
script must not execute untrusted code; it only records text/metadata into
``benchmark/local/external/`` (gitignored).  G13 extends this with GitHub reads.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="benchmark/local/external")
    parser.add_argument("--note", default="manual reviewed fixture refresh")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    record = {"recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "note": args.note}
    (out / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    print(out / "record.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
