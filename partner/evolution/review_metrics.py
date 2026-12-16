"""T13 evaluation metrics for the protocol review console.

Single source of truth shared by the web API (``/api/review/metrics`` and the
board) and the discussion assistant's background context.  Only user-confirmed
labels enter the baseline; the agent prelabel is never counted.  Keeping this
inside ``partner.evolution`` avoids ``evolution -> web`` imports (arch guard).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_CONFIRMED_LABELS = {"attach", "no_attach", "brief", "adequate"}
_CLASSES = ("misattached_artifact", "too_brief_reply")


def review_metrics(workspace: str | Path) -> dict[str, Any]:
    """T13 metrics: only user-confirmed labels enter the baseline; smoke is separate."""
    from partner.evolution import protocol_approval, review_loop
    from partner.protocol.rules import protocol_state

    ws = Path(workspace).expanduser().resolve()
    state = protocol_state()
    classes: list[dict[str, Any]] = []
    for cls in _CLASSES:
        path = ws / "share/review/case_sets" / f"{cls}-v1.jsonl"
        rows: list[dict[str, Any]] = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        confirmed = [r for r in rows if r.get("user_label") in _CONFIRMED_LABELS]
        if cls == "misattached_artifact":
            bad = sum(1 for r in confirmed
                      if r.get("user_label") == "no_attach"
                      and ((r.get("observed") or [{}])[-1].get("value") == "attach"))
            baseline = {"metric": "misattach_rate", "numerator": bad,
                        "denominator": len(confirmed),
                        "value": round(bad / len(confirmed), 4) if confirmed else None}
        else:
            bad = sum(1 for r in confirmed
                      if r.get("user_label") == "brief"
                      and ((r.get("observed") or [{}])[-1].get("value") == "brief"))
            baseline = {"metric": "brief_rate", "numerator": bad,
                        "denominator": len(confirmed),
                        "value": round(bad / len(confirmed), 4) if confirmed else None}
        classes.append({"class_id": cls, "candidates": len(rows),
                        "confirmed": len(confirmed), "baseline": baseline})
    rounds: list[dict[str, Any]] = []
    rounds_dir = ws / "share/review/rounds"
    if rounds_dir.is_dir():
        for run in sorted(rounds_dir.iterdir(), reverse=True)[:20]:
            vp = run / "verdict.json"
            if vp.is_file():
                try:
                    verdict = json.loads(vp.read_text(encoding="utf-8"))
                    rounds.append({"run": run.name, "verdict": verdict.get("verdict"),
                                   "reason": verdict.get("reason")})
                except (OSError, ValueError):
                    continue
    gate = review_loop.evaluate_gate(ws, user_requested=False)
    rubric = protocol_approval._rubric_state(ws)
    from partner.protocol.rules import load_rules

    return {
        "protocol_version": state["protocol_version"],
        "approved_rules": state["approved_rules"],
        "rules": [r.as_dict() for r in load_rules()],
        "rubric": {"status": rubric.get("status"), "approved_by": rubric.get("approved_by")},
        "classes": classes, "rounds": rounds,
        "trigger": gate.get("trigger"), "stop": gate.get("stop"),
        "costs": {"default_daily_rounds": 6, "daily_minutes": 60, "daily_model_calls": 300},
        "labels_export": "/api/review/export",
        "smoke_note": "only user_label confirmed cases enter baseline; agent_prelabel is never counted",
    }


__all__ = ["review_metrics"]
