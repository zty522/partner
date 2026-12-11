#!/usr/bin/env python3
"""Entry point for the feedback observer (installs the composition root first)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from partner.boot.composer import install  # noqa: E402

install(force=True)

from partner.evolution.feedback_observer import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
