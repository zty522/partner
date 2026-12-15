"""Trigger/stop loop for protocol-evolve (T14).

No calendar scheduling: trigger when a class accumulates >= N user-confirmed
cases or when the user clicks "run once"; stop when N consecutive rounds have
no supported verdict, no high-priority class remains, or the daily budget is
exhausted.  Values live in ``share/review/config.json`` and are adjustable.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping

from partner.evolution import review_store as store

VALID_VERDICTS = ("supported", "refuted", "confounded", "inconclusive")


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _state(workspace: str | Path) -> dict[str, Any]:
    path = Path(workspace).expanduser() / store.LOOP_STATE_REL
    data = store.read_json(path, {}) or {}
    if not isinstance(data, dict):
        data = {}
    state = {
        "date": data.get("date") or _today(),
        "rounds_today": int(data.get("rounds_today") or 0),
        "minutes_today": float(data.get("minutes_today") or 0.0),
        "model_calls_today": int(data.get("model_calls_today") or 0),
        "consecutive_no_supported": int(data.get("consecutive_no_supported") or 0),
        "selected_classes": list(data.get("selected_classes") or []),
        "run_requested_at": str(data.get("run_requested_at") or ""),
        "last_verdicts": list(data.get("last_verdicts") or [])[-20:],
    }
    if state["date"] != _today():
        state.update({"date": _today(), "rounds_today": 0, "minutes_today": 0.0,
                      "model_calls_today": 0})
    return state


def _save_state(workspace: str | Path, state: Mapping[str, Any]) -> None:
    store._write_private(Path(workspace).expanduser() / store.LOOP_STATE_REL,
                         json.dumps(dict(state), ensure_ascii=False, indent=2) + "\n")


def _confirmed_by_class(workspace: str | Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in store.load_cases(workspace):
        if row.get("user_label") not in (None, ""):
            cid = str(row.get("class_id") or "")
            counts[cid] = counts.get(cid, 0) + 1
    return counts


def set_selected_classes(workspace: str | Path, classes: list[str]) -> dict[str, Any]:
    config = store.ensure_config(workspace)
    limit = int(config.get("max_classes_per_round", 3))
    known = {row["class_id"] for row in store.load_classes(workspace)} or set(store.CLASS_BY_ID)
    cleaned = [str(c) for c in dict.fromkeys(classes) if str(c) in known]
    unknown = [str(c) for c in classes if str(c) not in known]
    if unknown:
        raise ValueError(f"unknown class id(s): {unknown}")
    if len(cleaned) > limit:
        raise ValueError(f"at most {limit} classes per round (got {len(cleaned)})")
    state = _state(workspace)
    state["selected_classes"] = cleaned
    _save_state(workspace, state)
    store.append_audit(workspace, "selected_classes", {"classes": cleaned})
    return state


def request_run(workspace: str | Path) -> dict[str, Any]:
    state = _state(workspace)
    state["run_requested_at"] = store.now_iso()
    _save_state(workspace, state)
    store.append_audit(workspace, "run_requested", {"at": state["run_requested_at"]})
    return state


def evaluate_gate(workspace: str | Path, *, user_requested: bool = False) -> dict[str, Any]:
    """Decide trigger/stop and the (<=3) classes for the next round."""

    config = store.ensure_config(workspace)
    state = _state(workspace)
    classes = store.load_classes(workspace)
    confirmed = _confirmed_by_class(workspace)
    selected = [c for c in state.get("selected_classes") or [] if c]
    limit = int(config.get("max_classes_per_round", 3))
    eligible = [c for c in classes if c.get("class_id") in selected] if selected else [
        c for c in classes if float(c.get("priority") or 0) >= float(config.get("high_priority_min", 0.3))
    ]
    eligible = eligible[:limit]
    reasons: list[str] = []
    stop = False
    stop_reason = ""
    if int(state.get("consecutive_no_supported") or 0) >= int(config.get("stop_after_no_supported_rounds", 2)):
        stop, stop_reason = True, "consecutive_no_supported_rounds"
    if int(state.get("rounds_today") or 0) >= int(config.get("max_rounds_per_day", 6)):
        stop, stop_reason = True, "daily_round_budget_exhausted"
    if float(state.get("minutes_today") or 0.0) >= float(config.get("max_minutes_per_day", 60)):
        stop, stop_reason = True, "daily_minute_budget_exhausted"
    if int(state.get("model_calls_today") or 0) >= int(config.get("max_model_calls_per_day", 300)):
        stop, stop_reason = True, "daily_model_call_budget_exhausted"
    if not eligible:
        stop, stop_reason = True, "no_high_priority_class"
    trigger = False
    if user_requested or bool(state.get("run_requested_at")):
        trigger = True
        reasons.append("user_requested_run_once")
    threshold = int(config.get("trigger_min_confirmed_cases", 20))
    ready = [c for c in eligible if confirmed.get(c["class_id"], 0) >= threshold]
    if ready:
        trigger = True
        reasons.append(f"confirmed_cases>={threshold}")
    if stop:
        trigger = False
        reasons.append(f"stopped:{stop_reason}")
    return {
        "trigger": bool(trigger and not stop),
        "stop": stop,
        "stop_reason": stop_reason,
        "reasons": reasons,
        "classes": [c["class_id"] for c in eligible],
        "confirmed_by_class": confirmed,
        "state": state,
        "config": config,
        "threshold": threshold,
        "needs_user_selection": not bool(selected),
    }


def record_round(workspace: str | Path, *, verdicts: Mapping[str, str] | None = None,
                 minutes: float = 0.0, model_calls: int = 0,
                 classes: list[str] | None = None) -> dict[str, Any]:
    """Record one completed round for budget/stop accounting."""

    state = _state(workspace)
    verdicts = dict(verdicts or {})
    invalid = [v for v in verdicts.values() if v not in VALID_VERDICTS]
    if invalid:
        raise ValueError(f"invalid verdict(s): {invalid}")
    supported = any(v == "supported" for v in verdicts.values())
    state["rounds_today"] = int(state["rounds_today"]) + 1
    state["minutes_today"] = round(float(state["minutes_today"]) + float(minutes or 0.0), 3)
    state["model_calls_today"] = int(state["model_calls_today"]) + int(model_calls or 0)
    state["consecutive_no_supported"] = 0 if supported else int(state["consecutive_no_supported"]) + 1
    state["run_requested_at"] = ""
    state["last_verdicts"].append({"at": store.now_iso(), "classes": list(classes or []),
                                   "verdicts": verdicts, "supported": supported,
                                   "minutes": float(minutes or 0.0), "model_calls": int(model_calls or 0)})
    state["last_verdicts"] = state["last_verdicts"][-20:]
    _save_state(workspace, state)
    store.append_audit(workspace, "round_recorded", {"verdicts": verdicts, "classes": list(classes or []),
                                                     "supported": supported, "minutes": float(minutes or 0.0),
                                                     "model_calls": int(model_calls or 0)})
    return state


__all__ = ["VALID_VERDICTS", "evaluate_gate", "record_round", "request_run", "set_selected_classes"]
