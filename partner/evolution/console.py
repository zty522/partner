"""Evolution console projection + local actions (G15).

The console is a read-mostly view over the same workspace state the daemon,
usage backlog, knowledge store and apply receipts use.  Actions are explicit,
audited and bounded; no UI-only state exists.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_EVENTS = 200
MAX_CANDIDATES = 20
ACTION_NAMES = ("pause", "resume", "run_now", "instruct", "approve")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_jsonl(path: Path, limit: int = 100) -> List[Dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in lines[-max(1, int(limit)):]:
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def evolution_snapshot(workspace: str | Path, *, repo_root: str | Path | None = None,
                       event_limit: int = 50) -> Dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    evo = ws / "state" / "evolution"
    daemon_state = _read_json(evo / "daemon_state.json", {}) or {}
    daemon = {
        "status": str(daemon_state.get("status") or "idle"),
        "owner_id": str(daemon_state.get("owner_id") or ""),
        "cycles_completed": int(daemon_state.get("cycles_completed") or 0),
        "cycles_today": int(daemon_state.get("cycles_today") or 0),
        "last_cycle_at": str(daemon_state.get("last_cycle_at") or ""),
        "pause_reason": str(daemon_state.get("pause_reason") or ""),
        "checkpoint": daemon_state.get("checkpoint") if isinstance(daemon_state.get("checkpoint"), dict) else {},
        "budget": {"max_cycles_per_day": int(daemon_state.get("max_cycles_per_day") or 24)},
        "lease_present": (evo / "daemon_lease.json").is_file(),
    }
    events = _read_jsonl(evo / "daemon_events.jsonl", limit=event_limit)
    cycles = _read_jsonl(evo / "daemon_cycles.jsonl", limit=20)
    try:
        from partner.usage.backlog import CandidateBacklog

        backlog = CandidateBacklog(ws).query(limit=MAX_CANDIDATES)
    except Exception:  # noqa: BLE001
        backlog = {"count": 0, "total": 0, "candidates": []}
    applied: List[Dict[str, Any]] = []
    applied_dir = evo / "applied"
    if applied_dir.is_dir():
        for path in sorted(applied_dir.glob("*/apply.json"))[-20:]:
            receipt = _read_json(path, {}) or {}
            applied.append({
                "candidate_id": str(receipt.get("candidate_id") or path.parent.name),
                "applied": bool(receipt.get("applied")),
                "rolled_back": bool(receipt.get("rolled_back")),
                "production_effective": bool(receipt.get("production_effective")),
                "reason": str(receipt.get("reason") or "")[:300],
                "applied_commit": str(receipt.get("applied_commit") or ""),
                "benchmark_ok": bool(((receipt.get("benchmark") or {}).get("candidate") or {}).get("ok")),
                "business": receipt.get("business") if isinstance(receipt.get("business"), dict) else {},
            })
    knowledge: List[Dict[str, Any]] = []
    try:
        from partner.knowledge.rsi_knowledge import RSIKnowledgeStore

        knowledge = RSIKnowledgeStore(repo_root).entries()[:20]
    except Exception:  # noqa: BLE001
        knowledge = []
    active_learning: List[Dict[str, Any]] = []
    candidates_dir = ws / "state" / "active_learning" / "candidates"
    if candidates_dir.is_dir():
        for path in sorted(candidates_dir.glob("*.json"))[-20:]:
            row = _read_json(path, {}) or {}
            active_learning.append({"candidate_id": str(row.get("candidate_id") or path.stem),
                                    "status": str(row.get("status") or "candidate"),
                                    "kind": str(row.get("kind") or "knowledge"),
                                    "title": str((row.get("knowledge") or {}).get("title") or "")})
    instructions = _read_jsonl(evo / "instructions.jsonl", limit=20)
    return {
        "schema_version": 1,
        "generated_at": _now(),
        "workspace": str(ws),
        "daemon": daemon,
        "timeline": events,
        "cycles": cycles,
        "candidates": backlog.get("candidates") or [],
        "candidate_total": int(backlog.get("total") or 0),
        "applied": applied,
        "knowledge": knowledge,
        "active_learning": active_learning,
        "instructions": instructions,
        "actions": {name: {"enabled": True} for name in ACTION_NAMES},
    }


def _active_evolution_job(workspace: Path) -> str:
    """Return an active self-improvement/evolution Job id, if any."""

    jobs_dir = workspace / "state" / "application" / "jobs"
    for path in sorted(jobs_dir.glob("job_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        flow_type = str(row.get("flow_type") or "")
        if flow_type not in {"self_improvement_cycle", "self_evolution",
                             "autonomous_evolution"}:
            continue
        if str(row.get("status") or "") in {"queued", "dispatched", "running", "checkpointed"}:
            return str(row.get("job_id") or "")
    return ""


def _submit_evolution_instruction(workspace: Path, text: str) -> Dict[str, Any]:
    """Start a real self-improvement Job for the console instruction.

    The old console only appended to instructions.jsonl; no daemon consumed it,
    so the user saw no reaction.  The instruction now enters the same Event Flow
    path as a normal self-improvement cycle.
    """

    active = _active_evolution_job(workspace)
    if active:
        return {"submitted": False, "reason": "evolution job already active",
                "job_id": active}
    try:
        from partner.kernel.ports import submit_self_improvement

        result = submit_self_improvement()(
            workspace_root=str(workspace), text=text, channel="evolution",
            sender_id="evolution-console", sender_name="进化控制台",
            persona_hint="01", project_id="agent_self_evolution",
            mode="self_improvement", scope="",
            execution_constraints={"evolution_cycle": True},
            report_policy="none",
            intent_contract={
                "workstream_type": "self_improvement",
                "original_request": text,
                "profile": "deep",
                "execution_constraints": {"evolution_cycle": True},
            },
        )
        return {"submitted": bool(result.job_id), "job_id": result.job_id,
                "route": result.route, "status": result.status,
                "message": result.message}
    except Exception as exc:  # noqa: BLE001 - console must report, not crash
        return {"submitted": False, "reason": f"{type(exc).__name__}: {exc}"}


def _record_instruction(workspace: Path, text: str) -> Dict[str, Any]:
    path = workspace / "state" / "evolution" / "instructions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": _now(), "instruction": str(text or "")[:2000]}
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "instruction": row}


def run_action(workspace: str | Path, action: str, payload: Optional[Dict[str, Any]] = None, *,
               repo_root: str | Path | None = None) -> Dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    action = str(action or "").strip()
    payload = payload if isinstance(payload, dict) else {}
    if action not in ACTION_NAMES:
        return {"ok": False, "error": f"unknown action: {action}"}
    from partner.evolution.daemon import EvolutionDaemon

    daemon = EvolutionDaemon(ws)
    if action == "pause":
        return {"ok": True, "daemon": daemon.pause(str(payload.get("reason") or "console"))}
    if action == "resume":
        return {"ok": True, "daemon": daemon.resume()}
    if action == "instruct":
        text = str(payload.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "instruction text is required"}
        recorded = _record_instruction(ws, text)
        submitted = _submit_evolution_instruction(ws, text)
        return {**recorded, "submission": submitted,
                "job_id": submitted.get("job_id") or ""}
    if action == "run_now":
        instructions = _read_jsonl(ws / "state" / "evolution" / "instructions.jsonl", limit=1)
        latest = str((instructions[-1] or {}).get("instruction") or "").strip() if instructions else ""
        if latest:
            submitted = _submit_evolution_instruction(ws, latest)
            if submitted.get("submitted"):
                return {"ok": True, "accepted": True, "started": True, **submitted}
        result: Dict[str, Any] = {"accepted": True, "started": True}

        def _run() -> None:
            try:
                EvolutionDaemon(ws).tick()
            except Exception:  # noqa: BLE001 - action errors are recorded by daemon
                pass

        thread = threading.Thread(target=_run, name="evolution-console-run-now", daemon=True)
        thread.start()
        result["thread"] = thread.name
        return result
    kind = str(payload.get("kind") or "")
    target = str(payload.get("target") or payload.get("candidate_id") or "")
    if not target:
        return {"ok": False, "error": "approve requires target/candidate_id"}
    if kind == "backlog":
        from partner.usage.backlog import CandidateBacklog

        try:
            return CandidateBacklog(ws).set_status(target, "accepted",
                                                  notes=str(payload.get("notes") or "console approved"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if kind == "knowledge":
        from partner.research.external_learning import ExternalLearner

        try:
            return ExternalLearner(ws, repo_root=repo_root).promote_candidate(target, approved=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": False, "error": f"unknown approve kind: {kind}"}


def timeline(workspace: str | Path, *, since: int = 0, limit: int = 100) -> Dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    rows = _read_jsonl(ws / "state" / "evolution" / "daemon_events.jsonl", limit=1000)
    for index, row in enumerate(rows):
        row.setdefault("seq", index + 1)
    start = max(0, int(since))
    selected = rows[start:start + max(1, min(int(limit), MAX_EVENTS))]
    return {"count": len(selected), "total": len(rows), "events": selected,
            "next_since": start + len(selected)}


__all__ = ["ACTION_NAMES", "evolution_snapshot", "run_action", "timeline"]
