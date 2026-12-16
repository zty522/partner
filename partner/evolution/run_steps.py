"""Read-only run-detail projection for self-evolution runs.

The self-evolution panel needs to answer "what is it doing right now?", but the
existing console snapshot (``/api/evolution``) intentionally stays small: it
projects queue/history metadata and only a coarse phase.  This module enriches
that view for ``GET /api/improve/evolution/runs`` with the real step trace from
``state/run_logs/<job_id>/events.jsonl`` and the files/outcome recorded in the
job's flow snapshot.

Design constraints:

* read-only; no state writes and no daemon/worker interaction;
* only the jobs that end up in ``current``/``history`` (plus ``current`` when it
  is not part of the latest history window) have their event logs/flow files
  read, and those reads are cached per request;
* event logs are streamed line by line and malformed lines are skipped;
* missing files degrade to empty steps/progress instead of raising;
* timestamps are emitted as ISO strings (numeric epoch values found in old
  queue/job records are converted to UTC ISO; never raw epoch numbers).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from partner.evolution import queue as evolution_queue
from partner.evolution.console import (
    _PHASE_LABELS,
    _SELF_EVOLUTION_FLOWS,
    _clean_evolution_text,
    _flow_outcome,
    _flow_summary,
    _human_phase,
    _now,
    _read_flow,
    _read_job,
    _self_evolution_jobs,
)

DEFAULT_LIMIT = 12
MAX_LIMIT = 30
MAX_STEPS = 40
MAX_EVENTS = 40
MAX_FILES = 100
MAX_ERROR_CHARS = 500

_ACTIVE_STATUSES = {"queued", "dispatched", "running", "checkpointed"}
_LIFECYCLE_FLOW = "lifecycle_notification"
# Plans recorded inside one job's event log include the top-level flow and its
# nested child flows (autonomous_evolution, autonomous_evolution_attempt, ...).
_EVOLUTION_PLAN_FLOWS = set(_SELF_EVOLUTION_FLOWS) | {"self_improvement_round"}
_EVENT_FILE_KEYS = ("files", "changed_files", "applied_files")
_EPOCH_RE = re.compile(r"^\d{9,}(?:\.\d+)?$")
# Event rows carry large ``input``/``output`` payloads after their compact
# header.  Read only the header (fields before the first payload) for event
# rows; fall back to a full parse when the log layout differs.
_EVENT_PAYLOAD_RE = re.compile(r'"(?:input|output)(?:_digest)?"\s*:')
_LINE_EVENT_MARKERS = ('"kind": "event"', '"kind":"event"')
_LINE_PLAN_MARKERS = ('"kind": "flow_plan"', '"kind":"flow_plan"')

# Chinese action labels for every node id used by the self-evolution flow
# definitions.  Kept here (rather than extending console._PHASE_LABELS) so the
# existing /api/evolution projection keeps its exact label semantics.  Unknown
# nodes fall back to console._PHASE_LABELS substring matching and then to a
# humanised node id.
_NODE_LABELS: Dict[str, str] = {
    # self_improvement_cycle / self_improvement_round
    "recall": "正在回顾历史记录",
    "notes_recall": "正在检索经验笔记",
    "observe_plan": "正在观察运行情况",
    "observe_execute": "正在收集运行观察",
    "evidence_seal": "正在封存证据",
    "opportunity_assess": "正在整理改进建议",
    "opportunity_select": "正在选择改进建议",
    "experiment_request": "正在发起隔离实验",
    "outcome_settle": "正在核验实验结果",
    "memory_consolidate": "正在整理记忆",
    "iterate_more": "正在决定是否继续迭代",
    "narrative": "正在整理记录",
    "send_message": "正在写自进化记录",
    "improvement_message_ack": "正在确认消息送达",
    "promote": "正在记录结果",
    "finish": "正在收尾",
    # autonomous_evolution
    "regression_trigger": "正在运行回归检查",
    "regression_track": "正在跟踪回归结果",
    "collect": "正在收集问题证据",
    "read_plan": "正在阅读问题与计划",
    "sources": "正在检索参考资料",
    "sources_extra": "正在补充参考资料",
    "audit": "正在审查现有实现",
    "counter": "正在统计候选问题",
    "supervise_synthesize": "正在归纳可改进点",
    "supervise_expectations_update": "正在更新预期",
    "route_plan": "正在规划下一步",
    "route_dispatch": "正在分派下一步",
    "issue_select": "正在选择要修的问题",
    "design": "正在设计候选改动",
    "design_confirm": "正在确认候选设计",
    "reconsider": "正在复核候选",
    "target_consistency": "正在检查修改范围一致性",
    "tests": "正在生成验证测试",
    "tests_preflight": "正在预检验证测试",
    "tests_review": "正在审查验证测试",
    "test_repair_v2": "正在修复验证测试",
    "tests_review_2": "正在复审验证测试",
    "freeze": "正在冻结候选改动",
    "attempt_loop": "正在隔离尝试修改",
    "decision": "正在判断结果",
    "notes_sync": "正在同步经验笔记",
    "release_baseline": "正在记录基线",
    "release_candidate": "正在运行候选",
    "release_compare": "正在比较发布结果",
    "failure_analyze": "正在分析失败原因",
    "apply_source": "正在写入生产源码",
    "runtime_reload": "正在重载运行时",
    "benchmark_gate": "正在运行基准门禁",
    "runtime_verify": "正在验证运行结果",
    "rollback": "正在回滚改动",
    "rollback_verify": "正在验证回滚",
    "record": "正在写入记录",
    "engine_continue": "正在决定是否继续",
    # autonomous_evolution_attempt
    "candidate": "正在生成候选改动",
    "critic": "正在审查候选改动",
    "isolate": "正在隔离验证",
    "baseline": "正在记录基线",
    "candidate_run": "正在运行候选",
    "compare": "正在比较结果",
    "analyze": "正在分析候选结果",
    "next_decide": "正在决定下一步",
    "budget_guard": "正在检查尝试预算",
    # self_evolution
    "observe": "正在观察运行情况",
    "diagnose": "正在诊断问题",
    "core_state": "正在读取核心状态",
    "core_commit": "正在提交核心改动",
    "core_settlement": "正在结算核心结果",
    "habit": "正在整理经验习惯",
    "resume": "正在恢复运行",
}


# ---------------------------------------------------------------------------
# scalar helpers
# ---------------------------------------------------------------------------

def normalize_limit(value: Any, *, default: int = DEFAULT_LIMIT,
                    low: int = 1, high: int = MAX_LIMIT) -> int:
    """Clamp a requested history limit to ``low..high``; invalid -> default."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def _epoch_iso(value: float) -> str:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return ""
    if ts != ts or ts in (float("inf"), float("-inf")) or ts == 0:
        return ""  # 0 is the legacy "unset timestamp" sentinel, not 1970
    if abs(ts) > 1e11:  # epoch milliseconds
        ts /= 1000.0
    try:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def _iso(value: Any) -> str:
    """Return an ISO timestamp string; convert numeric epochs, never crash."""
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    if isinstance(value, (int, float)):
        return _epoch_iso(float(value))
    text = str(value).strip()
    if not text:
        return ""
    if _EPOCH_RE.match(text):
        return _epoch_iso(float(text))
    return text


def _opt_iso(value: Any) -> Optional[str]:
    text = _iso(value)
    return text or None


def _first_iso(*values: Any) -> str:
    for value in values:
        text = _iso(value)
        if text:
            return text
    return ""


def _parse_ts(value: str) -> Optional[float]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Naive wall-clock values are interpreted in the server's local zone,
        # matching how the UI localises them.
        parsed = parsed.astimezone()
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _when_sort_key(value: str) -> Tuple[int, float, str]:
    ts = _parse_ts(value)
    if ts is None:
        return (0, 0.0, str(value or ""))
    return (1, ts, "")


def _duration_ms(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        return None
    return int(round(number))


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------

def _humanize_token(value: str) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"^[a-z0-9_]+\.", "", text)  # drop event-type namespace
    text = re.sub(r"[_\-./]+", " ", text).strip()
    return text or "event"


def _step_label(node_id: str, event_type: str = "") -> str:
    node = str(node_id or "").strip()
    lowered = node.lower()
    if lowered in _NODE_LABELS:
        return _NODE_LABELS[lowered]
    for needle, label in _PHASE_LABELS:
        if needle in lowered:
            return label
    event = str(event_type or "").strip().lower()
    for needle, label in _PHASE_LABELS:
        if needle in event:
            return label
    return _humanize_token(node or event)


# ---------------------------------------------------------------------------
# event log streaming
# ---------------------------------------------------------------------------

def _empty_run() -> Dict[str, Any]:
    return {
        "steps": [],
        "events": [],
        "done": 0,
        "running": 0,
        "planned_total": 0,
        "total": 0,
        "progress": {"done": 0, "total": 0},
        "current_node": "",
        "current_label": "",
    }


def _collect_plan(row: Dict[str, Any], plans: List[int]) -> None:
    plan = row.get("flow_plan")
    if not isinstance(plan, dict):
        return
    name = str(plan.get("name") or "")
    if name not in _EVOLUTION_PLAN_FLOWS:
        return
    nodes = plan.get("nodes")
    if isinstance(nodes, list) and nodes:
        plans.append(len(nodes))


def _event_key(row: Dict[str, Any]) -> str:
    event_id = str(row.get("event_id") or "")
    if event_id:
        return event_id
    return "|".join(
        str(row.get(name) or "")
        for name in ("flow_id", "node_id", "event_type", "attempt")
    )


def _apply_event_row(row: Dict[str, Any], steps: List[Dict[str, Any]],
                     open_steps: Dict[str, Dict[str, Any]]) -> None:
    phase = str(row.get("phase") or "").strip().lower()
    if phase not in {"started", "waiting", "finished", "retry_scheduled"}:
        return
    key = _event_key(row)
    node = str(row.get("node_id") or "")
    event_type = str(row.get("event_type") or "")
    label = _step_label(node, event_type)
    at = _iso(row.get("at"))
    if phase == "finished":
        status = ("failed" if str(row.get("status") or "").strip().lower()
                  in {"failed", "error", "cancelled"} else "completed")
        duration = _duration_ms(row.get("duration_ms"))
        step = open_steps.pop(key, None)
        if step is None:
            step = {"at": at, "node": node, "label": label,
                    "event_type": event_type, "status": status,
                    "duration_ms": duration}
            steps.append(step)
            return
        step["status"] = status
        step["duration_ms"] = duration
        if at:
            step["at"] = at
        if node:
            step["node"] = node
        if event_type:
            step["event_type"] = event_type
        if label:
            step["label"] = label
        return
    # started / waiting / retry_scheduled without a finish = running step.
    if key in open_steps:
        return
    step = {"at": at, "node": node, "label": label,
            "event_type": event_type, "status": "running",
            "duration_ms": None}
    open_steps[key] = step
    steps.append(step)


def _load_json_line(line: str) -> Optional[Dict[str, Any]]:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _load_event_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse an event row without decoding its potentially huge payloads."""
    if len(line) > 1024:
        match = _EVENT_PAYLOAD_RE.search(line)
        if match is not None and match.start() > 0:
            head = line[:match.start()].rstrip()
            if head.endswith(","):
                head = head[:-1].rstrip()
            try:
                row = json.loads(head + "}")
            except ValueError:
                row = None
            if (isinstance(row, dict) and row.get("kind") == "event"
                    and all(key in row for key in
                            ("phase", "node_id", "event_type", "at"))):
                return row
    return _load_json_line(line)


def _read_run_events(events_path: Path) -> Dict[str, Any]:
    """Stream one job's events.jsonl into steps/progress; tolerate garbage."""
    plans: List[int] = []
    steps: List[Dict[str, Any]] = []
    open_steps: Dict[str, Dict[str, Any]] = {}
    try:
        handle = events_path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return _empty_run()
    with handle:
        for line in handle:
            if not line or '"kind"' not in line:
                continue
            if any(marker in line for marker in _LINE_EVENT_MARKERS):
                row = _load_event_line(line)
            elif any(marker in line for marker in _LINE_PLAN_MARKERS):
                row = _load_json_line(line)
            else:
                continue
            if row is None:
                continue
            kind = row.get("kind")
            if kind == "flow_plan":
                _collect_plan(row, plans)
                continue
            if kind != "event":
                continue
            if str(row.get("flow_type") or "") == _LIFECYCLE_FLOW:
                continue
            _apply_event_row(row, steps, open_steps)

    done = sum(1 for step in steps if step["status"] in {"completed", "failed"})
    running = sum(1 for step in steps if step["status"] == "running")
    planned_total = max(plans) if plans else 0
    # Planned total is the largest self-evolution plan recorded in this job's
    # lineage (top-level flow + nested attempt flows).  Clamp so loops/retries
    # never report done > total; when no plan was logged, fall back to the
    # finished count (+1 for a running step).
    total = max(planned_total, done + (1 if running else 0))
    running_step = next((step for step in reversed(steps)
                         if step["status"] == "running"), None)
    last_step = steps[-1] if steps else None
    current = running_step or last_step or {}
    capped = steps[-MAX_STEPS:]
    events = [
        {"at": step["at"], "label": step["label"], "event_type": step["event_type"],
         "node": step["node"], "status": step["status"]}
        for step in capped[-MAX_EVENTS:]
    ]
    return {
        "steps": capped,
        "events": events,
        "done": done,
        "running": running,
        "planned_total": planned_total,
        "total": total,
        "progress": {"done": done, "total": total},
        "current_node": str(current.get("node") or ""),
        "current_label": str(current.get("label") or ""),
    }


# ---------------------------------------------------------------------------
# flow projection (files + settle outcome)
# ---------------------------------------------------------------------------

def _collect_files(value: Any, out: List[str], seen: set, depth: int = 0) -> None:
    if depth > 8 or len(out) >= MAX_FILES:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _EVENT_FILE_KEYS and isinstance(item, (list, tuple)):
                for entry in item:
                    if isinstance(entry, str):
                        text = entry.strip()
                        if text and text not in seen:
                            seen.add(text)
                            out.append(text)
                            if len(out) >= MAX_FILES:
                                return
            elif isinstance(item, (dict, list, tuple)):
                _collect_files(item, out, seen, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, (dict, list, tuple)):
                _collect_files(item, out, seen, depth + 1)


def _flow_projection(flow: Dict[str, Any]) -> Tuple[List[str], Dict[str, Any]]:
    outputs = flow.get("node_outputs") if isinstance(flow.get("node_outputs"), dict) else {}
    files: List[str] = []
    _collect_files(outputs, files, set())
    settle = outputs.get("outcome_settle") if isinstance(outputs.get("outcome_settle"), dict) else {}
    settle_sem = settle.get("semantic_output") if isinstance(settle.get("semantic_output"), dict) else {}
    return files, settle_sem


# ---------------------------------------------------------------------------
# job/queue field helpers
# ---------------------------------------------------------------------------

def _job_request(job: Dict[str, Any]) -> str:
    contract = job.get("intent_contract") if isinstance(job.get("intent_contract"), dict) else {}
    text = str(job.get("request") or contract.get("original_request") or "").strip()
    return text or "系统自动检测到的改进"


def _job_origin(job: Dict[str, Any]) -> str:
    contract = job.get("intent_contract") if isinstance(job.get("intent_contract"), dict) else {}
    origin = str(contract.get("origin") or job.get("origin") or "").strip().lower()
    if origin in {"user", "user_panel", "user_request", "user_console"}:
        return "user"
    return "auto"


def _job_apply(job: Dict[str, Any]) -> bool:
    contract = job.get("intent_contract") if isinstance(job.get("intent_contract"), dict) else {}
    constraints = contract.get("execution_constraints")
    if isinstance(constraints, dict) and "evolution_apply" in constraints:
        return bool(constraints.get("evolution_apply"))
    return False


def _queue_origin(entry: Dict[str, Any]) -> str:
    return "user" if str(entry.get("origin") or "user") == "user" else "auto"


def _entry_for_job(entries: List[Dict[str, Any]], job_id: str) -> Optional[Dict[str, Any]]:
    if not job_id:
        return None
    matches = [entry for entry in entries if str(entry.get("job_id") or "") == job_id]
    if not matches:
        return None
    for entry in matches:
        if str(entry.get("status") or "") == "running":
            return entry
    return matches[-1]


def _effective_status(job_status: str, entry_status: str) -> str:
    if job_status:
        return job_status
    return {"done": "completed", "failed": "failed",
            "running": "running", "queued": "queued"}.get(entry_status, entry_status or "")


def _terminal_outcome(flow: Dict[str, Any], job_status: str, entry_status: str,
                      production_effective: bool) -> str:
    if job_status:
        outcome = _flow_outcome(flow, job_status)
    elif entry_status == "done" and production_effective:
        outcome = "已完成"
    else:
        outcome = "未完成"
    if outcome == "已完成" and not production_effective:
        outcome = "未完成"
    return outcome


# ---------------------------------------------------------------------------
# per-request read cache
# ---------------------------------------------------------------------------

class _RunCache:
    """Cache job/flow/event reads within one API request."""

    def __init__(self, workspace: Path):
        self.workspace = workspace
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._flows: Dict[str, Dict[str, Any]] = {}
        self._runs: Dict[str, Dict[str, Any]] = {}

    def seed_job(self, job: Dict[str, Any]) -> None:
        job_id = str(job.get("job_id") or "")
        if job_id:
            self._jobs[job_id] = job

    def job(self, job_id: str) -> Dict[str, Any]:
        if not job_id:
            return {}
        if job_id not in self._jobs:
            self._jobs[job_id] = _read_job(
                self.workspace / "state" / "application" / "jobs" / f"{job_id}.json")
        return self._jobs[job_id]

    def flow(self, job: Dict[str, Any]) -> Dict[str, Any]:
        flow_id = str(job.get("flow_id") or "")
        if not flow_id:
            return {}
        if flow_id not in self._flows:
            self._flows[flow_id] = _read_flow(self.workspace, job)
        return self._flows[flow_id]

    def run(self, job_id: str) -> Dict[str, Any]:
        if not job_id:
            return _empty_run()
        if job_id not in self._runs:
            self._runs[job_id] = _read_run_events(
                self.workspace / "state" / "run_logs" / job_id / "events.jsonl")
        return self._runs[job_id]


# ---------------------------------------------------------------------------
# current / history projections
# ---------------------------------------------------------------------------

def _build_current(entries: List[Dict[str, Any]], active_job_id: str,
                   running_entry: Optional[Dict[str, Any]],
                   cache: _RunCache) -> Optional[Dict[str, Any]]:
    job_id = active_job_id
    entry = _entry_for_job(entries, job_id) if job_id else None
    if not job_id and isinstance(running_entry, dict):
        entry = running_entry
        job_id = str(running_entry.get("job_id") or "")
    if not job_id and entry is None:
        return None

    job = cache.job(job_id) if job_id else {}
    flow = cache.flow(job) if job else {}
    run = cache.run(job_id) if job_id else _empty_run()

    entry_text = str(entry.get("text") or "").strip() if isinstance(entry, dict) else ""
    request = entry_text or _job_request(job)
    origin = _queue_origin(entry) if isinstance(entry, dict) else _job_origin(job)

    job_status = str(job.get("status") or "") if job else ""
    entry_status = str(entry.get("status") or "") if isinstance(entry, dict) else ""
    if job_status in _ACTIVE_STATUSES:
        status = job_status
    elif entry_status == "running" or (not job_status and entry_status):
        status = "running" if entry_status == "running" else (
            "queued" if entry_status == "queued" else "running")
    elif job_status:
        status = job_status
    else:
        status = "running"

    created_at = _opt_iso(job.get("created_at"))
    if created_at is None and isinstance(entry, dict):
        created_at = _opt_iso(entry.get("at"))
    started_at = _opt_iso(job.get("started_at"))
    if started_at is None and isinstance(entry, dict):
        started_at = _opt_iso(entry.get("started_at"))

    phase = str(run.get("current_label") or "") or _human_phase(job, flow)
    return {
        "job_id": job_id,
        "request": request,
        "origin": origin,
        "status": status,
        "created_at": created_at,
        "started_at": started_at,
        "finished_at": None,
        "phase": phase,
        "current_step": str(run.get("current_node") or ""),
        "progress": dict(run.get("progress") or {"done": 0, "total": 0}),
        "steps": list(run.get("steps") or []),
    }


def _history_row(cand: Dict[str, Any], cache: _RunCache) -> Dict[str, Any]:
    is_queue = cand.get("source") == "queue"
    entry = cand.get("entry") if is_queue else None
    job = cand.get("job") if not is_queue else None
    job_id = str(cand.get("job_id") or "")
    if job is None and job_id:
        job = cache.job(job_id)
    job = job or {}
    flow = cache.flow(job) if job else {}
    run = cache.run(job_id) if job_id else _empty_run()
    files, settle_sem = _flow_projection(flow)

    entry_status = str(entry.get("status") or "") if isinstance(entry, dict) else ""
    job_status = str(job.get("status") or "") if job else ""
    effective_status = _effective_status(job_status, entry_status)
    origin = _queue_origin(entry) if isinstance(entry, dict) else "auto"
    source = origin
    source_label = "我提的要求" if source == "user" else "系统自动检测"

    if isinstance(entry, dict):
        request = str(entry.get("text") or "").strip() or _job_request(job)
        when = _first_iso(entry.get("finished_at"), entry.get("started_at"), entry.get("at"))
    else:
        request = _job_request(job)
        when = _first_iso(job.get("finished_at"), job.get("updated_at"), job.get("created_at"))
    if not when:
        when = _first_iso(job.get("finished_at"), job.get("updated_at"), job.get("created_at"))
    when = when or ""

    started_at = _opt_iso(job.get("started_at"))
    if started_at is None and isinstance(entry, dict):
        started_at = _opt_iso(entry.get("started_at"))
    finished_at = _opt_iso(job.get("finished_at"))
    if finished_at is None and isinstance(entry, dict):
        finished_at = _opt_iso(entry.get("finished_at"))

    if isinstance(entry, dict):
        production_effective = bool(entry.get("production_effective"))
        apply = bool(entry.get("apply")) if "apply" in entry else (origin == "user")
    else:
        production_effective = bool(settle_sem.get("production_effective"))
        apply = _job_apply(job)
    error = str(job.get("error") or "").strip()[:MAX_ERROR_CHARS] if job else ""

    if entry_status == "queued" and (not job_status or job_status == "queued"):
        status = "queued"
        outcome = "排队中"
    elif effective_status in _ACTIVE_STATUSES or entry_status == "running":
        status = effective_status or "running"
        outcome = "正在自进化"
    else:
        status = effective_status or "unknown"
        outcome = _terminal_outcome(flow, job_status, entry_status, production_effective)

    if outcome == "排队中":
        summary_raw = (str(entry.get("summary") or "").strip()
                       if isinstance(entry, dict) else "") or "等待前面的自进化任务完成。"
    elif outcome == "正在自进化":
        phase = str(run.get("current_label") or "") or _human_phase(job, flow)
        summary_raw = (str(entry.get("summary") or "").strip()
                       if isinstance(entry, dict) else "") or phase or "正在启动。"
    else:
        entry_summary = (str(entry.get("summary") or "").strip()
                         if isinstance(entry, dict) else "")
        if entry_summary:
            summary_raw = entry_summary
        else:
            flow_summary = _flow_summary(flow)
            if flow_summary:
                summary_raw = flow_summary
            elif outcome == "已完成":
                summary_raw = "这次自进化完成了流程，但没有留下可读总结。"
            else:
                summary_raw = "这次自进化没有形成可落地的改进，系统保留了记录。"

    return {
        "job_id": job_id,
        "when": when,
        "started_at": started_at,
        "finished_at": finished_at,
        "source": source,
        "source_label": source_label,
        "request": request,
        "outcome": outcome,
        "summary": _clean_evolution_text(summary_raw),
        "production_effective": production_effective,
        "status": status,
        "origin": origin,
        "apply": apply,
        "files": files,
        "error": error,
        "progress": dict(run.get("progress") or {"done": 0, "total": 0}),
        "steps": list(run.get("steps") or []),
        "events": list(run.get("events") or []),
    }


# ---------------------------------------------------------------------------
# public projection
# ---------------------------------------------------------------------------

def evolution_runs(workspace: str | Path, *, limit: int = DEFAULT_LIMIT) -> Dict[str, Any]:
    """Project run details for the self-evolution panel.

    Response shape is the contract consumed by the improve page; see the task
    schema.  This function never raises on malformed/missing workspace files.
    """
    ws = Path(workspace).expanduser().resolve()
    size = normalize_limit(limit)
    cache = _RunCache(ws)

    try:
        queue_state = evolution_queue.snapshot(ws, limit=200)
    except Exception:  # noqa: BLE001 - a broken queue ledger must not 500 the read
        queue_state = {"entries": [], "pending": [], "running": None, "active_job": ""}
    entries = [row for row in (queue_state.get("entries") or []) if isinstance(row, dict)]
    running_entry = queue_state.get("running") if isinstance(queue_state.get("running"), dict) else None
    pending_entries = [row for row in entries if str(row.get("status") or "") == "queued"]

    queue_view = [
        {
            "position": index + 1,
            "text": str(entry.get("text") or ""),
            "origin": _queue_origin(entry),
            "at": _iso(entry.get("at")),
            "job_id": str(entry.get("job_id") or ""),
        }
        for index, entry in enumerate(pending_entries)
    ]

    # Candidate history rows: queue entries (in queue order) + recent jobs that
    # are not represented by a queue entry.  Keep the job JSONs we already read
    # for the candidate set so the current/history projections reuse them.
    linked_job_ids = set()
    unlinked_texts = set()
    candidates: List[Dict[str, Any]] = []
    for entry in entries:
        job_id = str(entry.get("job_id") or "")
        if job_id:
            linked_job_ids.add(job_id)
        else:
            text = str(entry.get("text") or "").strip()
            if text:
                unlinked_texts.add(text)
        when = _first_iso(entry.get("finished_at"), entry.get("started_at"), entry.get("at"))
        candidates.append({"source": "queue", "entry": entry, "job_id": job_id, "when": when})

    try:
        recent_jobs = _self_evolution_jobs(ws, limit=size)
    except Exception:  # noqa: BLE001
        recent_jobs = []
    for job in recent_jobs:
        job_id = str(job.get("job_id") or "")
        if not job_id or job_id in linked_job_ids:
            continue
        request = str(job.get("request") or "").strip()
        if request and request in unlinked_texts:
            continue
        cache.seed_job(job)
        when = _first_iso(job.get("finished_at"), job.get("updated_at"), job.get("created_at"))
        candidates.append({"source": "job", "job": job, "job_id": job_id, "when": when})

    candidates.sort(key=lambda cand: _when_sort_key(cand.get("when") or ""), reverse=True)
    selected = candidates[:size]

    current = _build_current(entries, str(queue_state.get("active_job") or ""),
                             running_entry, cache)
    history = [_history_row(cand, cache) for cand in selected]

    if current is not None:
        status = "running"
    elif pending_entries:
        status = "queued"
    else:
        status = "idle"

    return {
        "generated_at": _now(),
        "status": status,
        "current": current,
        "queue": queue_view,
        "history": history,
    }


__all__ = ["DEFAULT_LIMIT", "MAX_LIMIT", "evolution_runs", "normalize_limit"]
