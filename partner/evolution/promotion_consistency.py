"""Promotion consistency regularization (CREAM, arXiv 2410.12735, ICLR 2025).

CREAM regularizes self-rewarding by refusing to learn from low-consistency
preference pairs: responses of near-equal quality should not be force-ranked
into a winner.  Here the "preference pair" is the promote/reject decision for a
self-evolution candidate; the regularizer downgrades an overconfident promote
(inconclusive) when the supporting signals contradict each other or when the
before/after metrics are near-equal or missing.

Deterministic and LLM-free, mirroring `critic_calibration`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_LEDGER_REL = os.path.join("state", "application", "calibration", "promotion_consistency.json")
_NEAR_DELTA = 1e-6


def _ledger_path(workspace: str) -> str:
    if not workspace:
        workspace = os.path.join(os.path.expanduser("~"), ".partner_scratch")
    return os.path.join(workspace, _LEDGER_REL)


def _load(workspace: str) -> list[dict[str, Any]]:
    p = _ledger_path(workspace)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as fh:
            rows = json.load(fh)
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(workspace: str, rows: list[dict[str, Any]]) -> None:
    p = _ledger_path(workspace)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)


def check(comparison: dict[str, Any], metrics_before: dict[str, Any],
          metrics_after: dict[str, Any], evidence_paths: list[str]) -> tuple[list[str], int]:
    """Return (flags, existing_evidence_count).

    Flags (each blocks an overconfident promote):
      - evidence_contradiction : regression passed but no evidence file exists.
      - near_equal_metrics     : promoted with near-equal before/after metrics.
      - missing_metrics_comparison : promoted without any before/after metrics.
    """
    flags: list[str] = []
    regression_passed = bool(comparison.get("regression_passed"))
    existing = [p for p in (evidence_paths or []) if Path(p).is_file()]
    if regression_passed and not existing:
        flags.append("evidence_contradiction")
    if str(comparison.get("decision") or "") == "promoted":
        mb = metrics_before or {}
        ma = metrics_after or {}
        if mb and ma:
            shared = [k for k in mb if k in ma and isinstance(mb[k], (int, float))
                      and isinstance(ma[k], (int, float))]
            if shared and all(abs(float(mb[k]) - float(ma[k])) < _NEAR_DELTA for k in shared):
                flags.append("near_equal_metrics")
        else:
            flags.append("missing_metrics_comparison")
    return flags, len(existing)


def record(workspace: str, candidate_id: str, decision: str,
           flags: list[str]) -> dict[str, Any]:
    rows = _load(workspace)
    row = {
        "ts": _now_iso(),
        "candidate_id": str(candidate_id or ""),
        "decision": str(decision or "inconclusive"),
        "flags": list(flags or []),
        "downgraded": bool(flags),
    }
    rows.append(row)
    _save(workspace, rows)
    return row


def history_conflict(workspace: str, candidate_id: str, decision: str) -> str:
    """Return the conflicting previous decision string, or '' if none.

    A past promote/reject that differs from the current decision (while the
    current one is not inconclusive) is a low-consistency signal.
    """
    rows = [r for r in _load(workspace) if r.get("candidate_id") == str(candidate_id or "")]
    if not rows:
        return ""
    prev = rows[-1].get("decision") or ""
    cur = str(decision or "")
    if prev and cur and prev != cur and cur != "inconclusive":
        return prev
    return ""


def _now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
