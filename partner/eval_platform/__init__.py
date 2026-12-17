"""Partner evaluation base: versioned suites, deterministic runner, compare/gate.

The evidence-gate adapter slot is left empty in this version; no external
verdict package is wired and no verdict rules live in this package.
"""
from __future__ import annotations

from .models import (
    EVAL_SCHEMA_VERSION,
    EVIDENCE_FORMAT,
    EXIT_GATE_ERROR,
    EXIT_GATE_FAIL,
    EXIT_GATE_PASS,
    GATE_FAIL,
    GATE_PASS,
)
from .service import EvalPlatform

__all__ = [
    "EVAL_SCHEMA_VERSION",
    "EVIDENCE_FORMAT",
    "EXIT_GATE_ERROR",
    "EXIT_GATE_FAIL",
    "EXIT_GATE_PASS",
    "GATE_FAIL",
    "GATE_PASS",
    "EvalPlatform",
]
