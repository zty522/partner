"""Evolution console projection + local actions (G15).

The console is a read-mostly view over the same workspace state the daemon,
usage backlog, knowledge store and apply receipts use.  Actions are explicit,
audited and bounded; no UI-only state exists.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.evolution import queue as evolution_queue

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


_SELF_EVOLUTION_FLOWS = {
    "self_improvement_cycle", "self_evolution", "autonomous_evolution",
    "autonomous_evolution_attempt",
}
_PHASE_LABELS = (
    ("regression_trigger", "正在运行回归检查"),
    ("regression_track", "正在跟踪回归结果"),
    ("collect", "正在收集问题证据"),
    ("read_plan", "正在阅读问题与计划"),
    ("audit", "正在审查现有实现"),
    ("supervise_synthesize", "正在归纳可改进点"),
    ("route_plan", "正在规划下一步"),
    ("route_dispatch", "正在分派下一步"),
    ("issue_select", "正在选择要修的问题"),
    ("design", "正在设计候选改动"),
    ("reconsider", "正在复核候选"),
    ("tests", "正在生成验证测试"),
    ("attempt_loop", "正在隔离尝试修改"),
    ("decision", "正在判断结果"),
    ("release", "正在比较发布结果"),
    ("observe_plan", "正在观察运行情况"),
    ("opportunity_assess", "正在整理改进建议"),
    ("opportunity_select", "正在选择改进建议"),
    ("experiment_request", "正在发起隔离实验"),
    ("outcome_settle", "正在核验实验结果"),
    ("narrative", "正在整理记录"),
    ("send_message", "正在写自进化记录"),
    ("promote", "正在记录结果"),
    ("candidate", "正在生成候选改动"),
    ("critic", "正在审查候选改动"),
    ("isolate", "正在隔离验证"),
    ("baseline", "正在记录基线"),
    ("candidate_run", "正在运行候选"),
    ("compare", "正在比较结果"),
)


def _human_phase(job: dict, flow: dict | None = None) -> str:
    current = str(job.get("current_event_id") or "")
    if not current and flow:
        ready = list(flow.get("ready_node_ids") or [])
        current = str(ready[0]) if ready else ""
    lowered = current.lower()
    for needle, label in _PHASE_LABELS:
        if needle in lowered:
            return label
    completed = list((flow or {}).get("completed_node_ids") or [])
    if completed:
        for needle, label in _PHASE_LABELS:
            if needle in str(completed[-1]).lower():
                return label
    return "正在处理"


def _read_job(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_flow(workspace: Path, job: dict) -> dict:
    flow_id = str(job.get("flow_id") or "")
    if not flow_id:
        return {}
    return _read_job(workspace / "state" / "event_flows" / f"{flow_id}.json")


def _self_evolution_jobs(workspace: Path, limit: int = 8) -> List[dict]:
    rows = []
    directory = workspace / "state" / "application" / "jobs"
    for path in directory.glob("job_*.json"):
        row = _read_job(path)
        if str(row.get("flow_type") or "") not in _SELF_EVOLUTION_FLOWS:
            continue
        contract = row.get("intent_contract") if isinstance(row.get("intent_contract"), dict) else {}
        if (contract.get("candidate_flow") or contract.get("candidate_group")
                or str(row.get("request") or "").startswith("【候选轮")):
            # Candidate-round child jobs are internal lineage, not user history.
            continue
        rows.append(row)
    rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return rows[:limit]


def _flow_summary(flow: dict) -> str:
    outputs = flow.get("node_outputs") if isinstance(flow.get("node_outputs"), dict) else {}
    for node in ("narrative", "send_message", "send", "final_summary",
                 "final_state", "outcome_settle", "decision"):
        row = outputs.get(node) if isinstance(outputs.get(node), dict) else {}
        sem = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
        text = str(row.get("message") or sem.get("message") or "").strip()
        if text:
            return text
    return ""


def _clean_evolution_text(text: str, limit: int = 700) -> str:
    value = str(text or "")
    value = re.sub(r"`?job_[0-9a-fA-F]+`?", "", value)
    value = re.sub(r"`?cand_[0-9A-Za-z_-]+`?", "", value)
    value = re.sub(r"/[A-Za-z0-9_./-]{12,}", "", value)
    value = re.sub(r"\b(?:cycle|candidate_id|flow_id|job_id|benchmark|pytest)\b", "", value, flags=re.I)
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    return value[:limit]


def _flow_outcome(flow: dict, job_status: str) -> str:
    """Outcome for a user record: job completion alone is not success."""

    outputs = flow.get("node_outputs") if isinstance(flow.get("node_outputs"), dict) else {}
    settle = outputs.get("outcome_settle") if isinstance(outputs.get("outcome_settle"), dict) else {}
    settle_sem = settle.get("semantic_output") if isinstance(settle.get("semantic_output"), dict) else {}
    if settle_sem.get("child_status") in {"failed", "cancelled"}:
        return "未完成"
    if settle_sem.get("production_effective") is False and settle_sem:
        return "未完成"
    decision = outputs.get("decision") if isinstance(outputs.get("decision"), dict) else {}
    decision_sem = decision.get("semantic_output") if isinstance(decision.get("semantic_output"), dict) else {}
    if str(decision_sem.get("decision") or "") in {"reject", "rejected", "inconclusive", "revise"}:
        return "未完成"
    if job_status == "completed":
        return "已完成"
    if job_status == "cancelled":
        return "已取消"
    return "未完成"


def _self_evolution_view(workspace: Path) -> Dict[str, Any]:
    jobs = _self_evolution_jobs(workspace, limit=8)
    current = None
    last = None
    records: List[Dict[str, Any]] = []
    for job in jobs:
        flow = _read_flow(workspace, job)
        status = str(job.get("status") or "")
        active = status in {"queued", "dispatched", "running", "checkpointed"}
        if active and current is None:
            current = {"when": str(job.get("created_at") or ""),
                       "phase": _human_phase(job, flow),
                       "summary": _flow_summary(flow) or _human_phase(job, flow)}
        outcome = "正在自进化" if active else _flow_outcome(flow, status)
        summary = ""
        if active:
            summary = _human_phase(job, flow)
        else:
            summary = _flow_summary(flow) or (
                "这次自进化完成了流程，但没有留下可读总结。"
                if outcome == "已完成" else
                "这次自进化没有形成可落地的改进，系统保留了记录。")
        record = {"when": str(job.get("finished_at") or job.get("updated_at") or job.get("created_at") or ""),
                  "outcome": outcome,
                  "summary": _clean_evolution_text(summary)}
        records.append(record)
        if not active and last is None:
            last = record
    instructions = _read_jsonl(workspace / "state" / "evolution" / "instructions.jsonl", limit=8)
    feed: List[Dict[str, Any]] = []
    for row in instructions[-5:][::-1]:
        text = str(row.get("instruction") or "").strip()
        at = str(row.get("at") or "")
        status = "尚未开始"
        for job in jobs:
            created = str(job.get("created_at") or "")
            if not created or not at or created < at:
                continue
            job_status = str(job.get("status") or "")
            if job_status in {"queued", "dispatched", "running", "checkpointed"}:
                status = "正在自进化"
            elif job_status == "completed":
                status = _flow_outcome(_read_flow(workspace, job), "completed")
            else:
                status = "未完成"
            break
        feed.append({"when": at, "text": text, "status": status})
    queue_state = evolution_queue.snapshot(workspace)
    by_job = {str(job.get("job_id") or ""): job for job in jobs}
    linked = {str(row.get("job_id") or "") for row in queue_state.get("entries") or []
              if row.get("job_id")}
    queue_texts = {str(row.get("text") or "").strip()
                   for row in queue_state.get("entries") or []}
    history: List[Dict[str, Any]] = []
    for row in queue_state.get("entries") or []:
        job = by_job.get(str(row.get("job_id") or ""))
        status = str(row.get("status") or "")
        if status == "queued":
            outcome, summary = "排队中", "等待前面的自进化任务完成。"
        elif status == "running":
            outcome = "正在自进化"
            summary = _human_phase(job or {}, _read_flow(workspace, job or {})) if job else "正在启动。"
        else:
            outcome = ("已完成" if status == "done" and row.get("production_effective")
                       else "未完成")
            summary = str(row.get("summary") or "").strip() or "没有留下可读总结。"
        history.append({
            "when": str(row.get("finished_at") or row.get("started_at") or row.get("at") or ""),
            "source": "user" if str(row.get("origin") or "user") == "user" else "auto",
            "source_label": "我提的要求" if str(row.get("origin") or "user") == "user" else "系统自动检测",
            "request": str(row.get("text") or ""),
            "outcome": outcome,
            "summary": _clean_evolution_text(summary),
            "production_effective": bool(row.get("production_effective")),
        })
    for job in jobs:
        job_id = str(job.get("job_id") or "")
        if job_id in linked:
            continue
        if str(job.get("request") or "").strip() in queue_texts:
            continue
        flow = _read_flow(workspace, job)
        status = str(job.get("status") or "")
        active = status in {"queued", "dispatched", "running", "checkpointed"}
        outcome = "正在自进化" if active else _flow_outcome(flow, status)
        summary = _human_phase(job, flow) if active else (
            _flow_summary(flow) or "没有留下可读总结。")
        settle = (flow.get("node_outputs") or {}).get("outcome_settle") or {}
        settle_sem = settle.get("semantic_output") or {}
        if outcome == "已完成" and not settle_sem.get("production_effective"):
            outcome = "未完成"
        history.append({
            "when": str(job.get("finished_at") or job.get("updated_at") or job.get("created_at") or ""),
            "source": "auto",
            "source_label": "系统自动检测",
            "request": str(job.get("request") or "系统自动检测到的改进"),
            "outcome": outcome,
            "summary": _clean_evolution_text(summary),
            "production_effective": bool(settle_sem.get("production_effective")),
        })
    replay_dir = Path(workspace) / "state" / "evolution" / "replays"
    if replay_dir.is_dir():
        for replay_path in sorted(replay_dir.glob("*.json")):
            try:
                payload = json.loads(replay_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            decision = str(payload.get("decision") or "inconclusive")
            history.append({
                "when": str(payload.get("created_at") or ""),
                "source": "replay",
                "source_label": "可复现回放",
                "request": str(payload.get("request") or "自进化回放"),
                "outcome": "回放通过" if decision == "promoted" else "回放未通过",
                "summary": _clean_evolution_text(str(payload.get("summary") or "")),
                "production_effective": False,
                "report_path": str(payload.get("report_path") or replay_path),
            })
    history.sort(key=lambda row: str(row.get("when") or ""), reverse=True)
    return {"status": "running" if current else "idle",
            "current": current, "last": last, "records": records,
            "instructions": feed, "queue": queue_state, "history": history[:30]}


def evolution_runs(workspace: str | Path, *, limit: int = 12) -> Dict[str, Any]:
    """Read-only run details for the self-evolution panel (steps/progress).

    Thin entry point so callers/tests can reach the projection through the
    console module; the implementation lives in ``partner.evolution.run_steps``
    and does not change ``evolution_snapshot`` semantics.
    """
    from partner.evolution.run_steps import evolution_runs as _project

    return _project(workspace, limit=limit)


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
    self_evolution = _self_evolution_view(ws)
    return {
        "schema_version": 1,
        "generated_at": _now(),
        "workspace": str(ws),
        "self_evolution": self_evolution,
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
            workspace_root=str(workspace), text=text, channel="web",
            sender_id="web:local-operator:01", sender_name="本机管理员",
            persona_hint="01", project_id="agent_self_evolution",
            mode="self_improvement", scope="",
            execution_constraints={"evolution_cycle": True, "evolution_apply": True},
            report_policy="none",
            intent_contract={
                "workstream_type": "self_improvement",
                "original_request": text,
                "profile": "deep",
                "execution_constraints": {"evolution_cycle": True, "evolution_apply": True},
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
        queued = evolution_queue.enqueue(ws, text, origin="user")
        return {**recorded, **queued}
    if action == "run_now":
        # Kept for API compatibility; the console no longer exposes a button.
        result = evolution_queue.tick(ws)
        return {"ok": True, "accepted": True, "started": bool(result.get("running")),
                "queue": result}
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


__all__ = ["ACTION_NAMES", "evolution_runs", "evolution_snapshot", "run_action", "timeline"]
