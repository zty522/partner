"""Budgeted auto-lab trigger from real failures/user needs.

The trigger is intentionally conservative: at most N runs per day, a cooldown,
and explicit evidence.  It starts the existing self-evolution lab (which runs
isolate/canary/promotion); it never applies production changes by itself.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

AUTO_LAB_REL = Path("state") / "evolution" / "auto_lab.json"
MAX_PER_DAY = 2
COOLDOWN_HOURS = 6


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / AUTO_LAB_REL


def _load(workspace: str | Path) -> Dict[str, Any]:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace: str | Path, data: Dict[str, Any]) -> None:
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def should_trigger(workspace: str | Path, *, now: Optional[float] = None,
                   max_per_day: int = MAX_PER_DAY,
                   cooldown_hours: float = COOLDOWN_HOURS) -> Dict[str, Any]:
    now = float(now if now is not None else time.time())
    data = _load(workspace)
    runs = [float(value) for value in (data.get("runs") or []) if isinstance(value, (int, float))]
    day_start = now - (now % 86400)
    today = [value for value in runs if value >= day_start]
    last = max(runs) if runs else 0.0
    if len(today) >= max_per_day:
        return {"ok": False, "reason": "daily budget exhausted", "today": len(today)}
    if last and (now - last) < cooldown_hours * 3600:
        return {"ok": False, "reason": "cooldown active",
                "next_after_seconds": int(cooldown_hours * 3600 - (now - last))}
    return {"ok": True, "reason": "budget available", "today": len(today)}


def trigger_auto_lab(workspace: str | Path, *, evidence: Iterable[str],
                     reason: str = "auto lab from real failure",
                     flow_definition: Optional[Dict[str, Any]] = None,
                     run_flow_canary: bool = True,
                     starter: Optional[Callable[..., Dict[str, Any]]] = None,
                     now: Optional[float] = None) -> Dict[str, Any]:
    refs = [str(value) for value in evidence if str(value).strip()]
    if not refs:
        return {"ok": False, "reason": "no evidence refs"}
    gate = should_trigger(workspace, now=now)
    if not gate.get("ok"):
        return {"ok": False, "reason": gate["reason"]}
    starter = starter or _start_lab
    try:
        result = starter(str(workspace), reason=reason, evidence=refs,
                         flow_definition=flow_definition,
                         run_flow_canary=bool(run_flow_canary),
                         apply_production=False,
                         require_actionable_candidate=True)
    except Exception as exc:  # noqa: BLE001 - auto-lab must not break the caller
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    if result.get("started"):
        data = _load(workspace)
        data["runs"] = list(data.get("runs") or []) + [float(now if now is not None else time.time())]
        data["last_job_id"] = result.get("job_id")
        data["last_evidence"] = refs[:10]
        _save(workspace, data)
    return {"ok": bool(result.get("started")), "lab": result, "gate": gate}


def _start_lab(workspace: str, **kwargs: Any) -> Dict[str, Any]:
    from partner.evolution.lab import start_lab

    return start_lab(workspace, **kwargs)


def maybe_trigger_runtime_auto_lab(workspace: str | Path, *, job_id: str,
                                   status: str, project_id: str = "",
                                   flow_type: str = "", starter=None,
                                   now: Optional[float] = None) -> Dict[str, Any]:
    """Runtime hook: opt-in via PARTNER_AUTO_LAB_RUNTIME=1; never recurses into labs."""

    import os

    if str(status) != "failed":
        return {"ok": False, "reason": "job did not fail"}
    if str(project_id) == "agent_self_evolution" or str(flow_type) == "self_evolution":
        return {"ok": False, "reason": "self-evolution job excluded"}
    if str(os.environ.get("PARTNER_AUTO_LAB_RUNTIME") or "").strip().lower() not in {
            "1", "true", "yes"}:
        return {"ok": False, "reason": "runtime auto-lab disabled"}
    evidence = [f"{job_id}: failed"]
    try:
        from partner.evolution.feedback_observer import observer_evidence_refs

        evidence.extend(observer_evidence_refs(workspace, limit=3))
    except Exception:  # noqa: BLE001 - observer evidence is optional
        pass
    if starter is None:
        # Production path: auto-detected work joins the same single-process
        # evolution queue as user requests instead of starting a parallel lab.
        gate = should_trigger(workspace, now=now)
        if not gate.get("ok"):
            return {"ok": False, "reason": gate["reason"], "gate": gate}
        try:
            from partner.evolution.queue import enqueue

            text = ("系统自动检测到运行问题，请进行自进化调查与修复："
                    + "；".join(refs[:3]))
            result = enqueue(workspace, text, origin="auto")
            data = _load(workspace)
            data["runs"] = list(data.get("runs") or []) + [float(now if now is not None else time.time())]
            data["last_evidence"] = refs[:10]
            _save(workspace, data)
            return {"ok": bool(result.get("ok")), "queued": result, "gate": gate}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    return trigger_auto_lab(workspace, evidence=evidence,
                            reason="auto lab from runtime job failure",
                            starter=starter, now=now)


__all__ = ["AUTO_LAB_REL", "COOLDOWN_HOURS", "MAX_PER_DAY",
           "maybe_trigger_runtime_auto_lab", "should_trigger", "trigger_auto_lab"]
