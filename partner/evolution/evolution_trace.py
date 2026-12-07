"""Evolution trace annotation (arXiv 2507.21046 survey framework).

A Survey of Self-Evolving Agents (2025-07) organizes self-evolution around
foundational dimensions: WHAT to evolve (model / memory / tool / architecture /
rule), WHEN to evolve (intra-test-time / training / continuous), HOW to evolve
(adaptation method), and WHERE it applies (scope).

This module standardizes every partner evolution intervention into an
append-only trace so the "what / when / how" of each change is auditable
instead of being buried in prose records.

Deterministic and LLM-free.
"""
from __future__ import annotations

import json
import os
from typing import Any

_TRACE_REL = os.path.join("state", "application", "calibration", "evolution_trace.jsonl")

# Component inference from change/candidate text (best-effort keyword marks).
_COMPONENT_MARKS = (
    ("memory", ("memory", "notes", "recall", "episodic", "scenario")),
    ("model", ("prompt", "llm", "model", "instruction", "judge", "critic")),
    ("architecture", ("flow", "event", "node", "worker", "route", "supervisor")),
    ("tool", ("tool", "skill", "command", "api")),
    ("rule", ("rule", "prune", "policy", "threshold")),
)


def infer_component(change_text: str) -> str:
    text = str(change_text or "").lower()
    for name, marks in _COMPONENT_MARKS:
        if any(m in text for m in marks):
            return name
    return "code"


def _trace_path(workspace: str) -> str:
    if not workspace:
        workspace = os.path.join(os.path.expanduser("~"), ".partner_scratch")
    return os.path.join(workspace, _TRACE_REL)


def append(workspace: str, kind: str, component: str, phase: str, method: str,
           scope: str = "", detail: dict[str, Any] | None = None) -> dict[str, Any]:
    """Append one what/when/how trace row (JSONL)."""
    row = {
        "ts": _now_iso(),
        "kind": str(kind or "unknown"),
        "what": str(component or infer_component("")),
        "when": str(phase or "continuous"),
        "how": str(method or "record"),
        "where": str(scope or ""),
        "detail": detail or {},
    }
    p = _trace_path(workspace)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def load(workspace: str, limit: int = 500) -> list[dict[str, Any]]:
    p = _trace_path(workspace)
    rows: list[dict[str, Any]] = []
    if not os.path.exists(p):
        return rows
    try:
        with open(p, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def summary(workspace: str, limit: int = 200) -> str:
    """Render a compact what/when/how breakdown for audit."""
    rows = load(workspace, limit)
    if not rows:
        return ""
    by_what: dict[str, int] = {}
    by_when: dict[str, int] = {}
    by_how: dict[str, int] = {}
    for r in rows:
        by_what[str(r.get("what") or "?")] = by_what.get(str(r.get("what") or "?"), 0) + 1
        by_when[str(r.get("when") or "?")] = by_when.get(str(r.get("when") or "?"), 0) + 1
        by_how[str(r.get("how") or "?")] = by_how.get(str(r.get("how") or "?"), 0) + 1
    parts = [
        "what=" + json.dumps(by_what, ensure_ascii=False),
        "when=" + json.dumps(by_when, ensure_ascii=False),
        "how=" + json.dumps(by_how, ensure_ascii=False),
    ]
    return "；".join(parts)


def _now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
