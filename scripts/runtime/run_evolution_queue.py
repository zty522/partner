#!/usr/bin/env python
"""Dedicated single-process self-evolution queue worker."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.boot.composer import ensure_installed  # noqa: E402
from partner.evolution.queue import tick  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ensure_installed()
    parser = argparse.ArgumentParser(description="Partner self-evolution queue")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args(argv)
    while True:
        try:
            tick(args.workspace)
        except Exception as exc:  # noqa: BLE001 - worker must survive
            print(f"evolution queue tick failed: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(max(0.5, float(args.interval)))


if __name__ == "__main__":
    raise SystemExit(main())
