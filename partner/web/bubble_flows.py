"""Structured bubble trace projection: plan blocks + flow boxes + events.

Additive projection layered on top of the legacy BubbleView fields (which stay
authoritative in ``bubble_view.py``).  Sources:

* ``state/run_logs/<job_id>/events.jsonl`` — authoritative for flows/events
  (``run_intake``, ``flow_plan``, ``event`` started/finished rows,
  ``job_terminal``);
* ``state/event_flows/<flow_id>.json`` — enriches events with node summaries
  (headline/outcome/claims/evidence/artifacts/metrics/timing), node outputs,
  flow status/version/selected_route;
* legacy ``steps``/``cua`` on the record — fallback when no run log events
  exist, so old bubbles never render blank.

All output is JSON-serializable, bounded and redacted.  Nothing here mutates
its inputs.
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import OrderedDict
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

TRACE_VERSION = 1

MAX_FLOWS = 30
MAX_FLOW_EVENTS = 200
MAX_LEGACY_EVENTS = 200
MAX_STRING = 4000
MAX_EXCERPT = 2000
MAX_SUMMARY = 180
MAX_ANSWER_SUMMARY = 140
MAX_DETAIL_LIST = 50
MAX_ACTIONS = 200
MAX_PLAN_STEPS = 50
MAX_GOAL = 2000
CACHE_MAX = 256

_SECRET_PARTS = (
    "api_key", "apikey", "authorization", "access_token", "refresh_token",
    "token", "password", "passwd", "secret", "cookie",
)

# Keys dropped from the compact output projection / output excerpt: they carry
# inputs or repeated payload references, never user-facing detail.
_OUTPUT_DROP_KEYS = {
    "input", "inputs", "upstream", "flow_outputs", "messages",
    "recent_messages", "llm_trace_refs", "raw_output", "trace", "logs",
    "debug", "thinking", "prompt", "system_prompt", "cua",
}
_SEMANTIC_DROP_KEYS = {
    "input", "inputs", "upstream", "flow_outputs", "messages",
    "recent_messages", "llm_trace_refs", "cua", "outputs",
}
# Only these semantic_output keys are consumed by the projection; large recall
# payloads (notes/opportunities) are deliberately excluded from the compact
# cache so projecting all conversations stays fast.
_SEMANTIC_KEEP_KEYS = (
    "goal", "route", "reason", "primary_route", "legacy_route", "side_routes",
    "flows", "acceptance_criteria", "summary", "answer", "message", "text",
    "plan", "steps", "next_goals", "next_event_candidates", "session_id",
    "verified", "action_count", "audit_count", "delivered", "web_visible",
    "accepted", "suppressed", "model_calls", "enabled", "selected", "round",
    "mode", "profile", "path", "files", "question", "issues", "warnings",
    "evidence_refs", "claims", "artifacts", "metrics", "error",
)
_EXCERPT_DROP_KEYS = {
    "actions", "approvals", "cua", "flow_outputs", "upstream", "input",
    "inputs", "messages", "recent_messages", "llm_trace_refs",
}

_PENDING_DECISIONS = {"", "pending", "requested", "awaiting", "awaiting_approval"}
_PENDING_STATUSES = {"pending", "requested", "awaiting", "awaiting_approval", "queued"}

_RUNNING_WORDS = {
    "running", "queued", "pending", "waiting", "active", "started",
    "in_progress", "preparing", "planning", "working", "assigned", "dispatched",
    "retry_scheduled", "suspended_waiting",
}
_FAILED_WORDS = {"failed", "error", "blocked", "expired", "timeout", "timed_out", "denied"}
_CANCELLED_WORDS = {"cancelled", "canceled", "stopping", "stopped"}
_DONE_WORDS = {
    "done", "completed", "complete", "succeeded", "success", "final", "finalized", "ok",
}

# ---------------------------------------------------------------------------
# Chinese label maps (unknown -> raw event_type / flow_type)
# ---------------------------------------------------------------------------

EVENT_LABELS = {
    "interaction.entry_reply": "生成回复",
    "interaction.intent_synthesize": "理解请求",
    "computer_use.prepare": "准备电脑操作",
    "computer_use.plan": "规划电脑操作",
    "computer_use.run": "执行电脑操作",
    "computer_use.verify": "验证电脑操作结果",
    "computer_use.compose": "撰写结果",
    "delivery.send_text": "发送",
    "delivery.verify": "送达确认",
    "delivery.channel_route": "发送路由",
    "delivery.channel_ack": "渠道回执",
    "supervise.round_plan": "本轮计划",
    "supervise.expectations_update": "更新预期",
    "supervise.issue_select": "选择议题",
    "supervise.route_dispatch": "派发路由",
    "supervise.route_plan": "规划路由",
    "supervise.synthesize": "综合汇总",
    "core.route_next": "下一步决策",
    "core.state_build": "构建状态",
    "core.commitment_freeze": "冻结承诺",
    "core.settlement": "结算",
    "project.plan_propose": "项目规划",
    "project.agent_action": "执行动作",
    "project.action_execute": "执行动作",
    "project.outcome_verify": "结果验证",
    "project.outcome_reflect": "结果反思",
    "project.state_inspect": "检查项目状态",
    "presentation.message_compose": "撰写消息",
    "presentation.message_critic": "润色检查",
    "presentation.message_deduplicate": "去重",
    "presentation.notification_decide": "通知决策",
    "commitment.prior_recall": "承诺先验",
    "commitment.bet_record": "记录承诺",
    "commitment.bet_execute": "执行承诺",
    "commitment.reply_reconcile": "回复对账",
    "memory.context_recall": "回忆上下文",
    "memory.lesson_extract": "提炼经验",
    "notes.recall": "读取笔记",
    "notes.promote": "沉淀笔记",
    "notes.evolution_sync": "同步笔记",
    "notification.lifecycle_compose": "回执生成",
    "notification.lifecycle_critic": "回执检查",
    "cycle.report_decision": "报告决策",
    "cycle.delivery_settle": "交付结算",
    "active_learning.source_retrieve": "检索来源",
    "evolution.reflect_to_evolve": "反思自进化",
    "self_evolution.issue_observe": "观察进化议题",
    "improvement.evidence_seal": "封存改进证据",
    "improvement.experiment_request": "申请改进实验",
    "improvement.observe_execute": "执行观察",
    "improvement.observe_plan": "规划观察",
    "improvement.opportunity_assess": "评估改进机会",
    "improvement.opportunity_select": "选择改进机会",
    "improvement.recall": "回忆改进经验",
    "improvement.finish": "完成改进",
    "improvement.iteration_controller": "改进迭代控制",
    "improvement.memory_consolidate": "巩固改进记忆",
    "improvement.narrative": "撰写改进叙述",
    "improvement.outcome_settle": "改进结果结算",
}

_EVENT_PREFIX_LABELS = (
    ("commitment.", "承诺/下注"),
    ("notes.", "笔记"),
    ("notification.", "通知"),
    ("autoevolution.", "自进化"),
    ("improvement.", "自进化改进"),
    ("self_evolution.", "自进化"),
    ("evolution.", "自进化"),
    ("supervise.", "监督"),
)

FLOW_LABELS = {
    "direct": "直接回复",
    "direct_answer": "直接回复",
    "computer_use": "电脑操作",
    "project_iteration": "项目迭代",
    "iteration": "项目迭代",
    "project_research_cycle": "研究循环",
    "project_cycle_round": "迭代轮次",
    "autonomous_evolution": "自进化",
    "autonomous_evolution_attempt": "自进化",
    "self_improvement_cycle": "自进化",
    "self_evolution_guard": "自进化/安全边界",
    "guard": "自进化/安全边界",
    "pdf_report": "PDF 报告",
    "lifecycle_notification": "生命周期通知",
    "message_delivery": "消息投递",
    "legacy": "历史记录",
}


def event_label(event_type: Any) -> str:
    """Chinese readable label for an event_type; unknown -> raw event_type."""
    raw = _text(event_type).strip()
    if not raw:
        return ""
    label = EVENT_LABELS.get(raw)
    if label:
        return label
    lowered = raw.lower()
    for prefix, mapped in _EVENT_PREFIX_LABELS:
        if lowered.startswith(prefix):
            return mapped
    return raw


def flow_label(flow_type: Any, name: Any = "") -> str:
    """Chinese label for a flow; unknown -> raw flow_type."""
    for key in (flow_type, name):
        raw = _text(key).strip()
        if not raw:
            continue
        label = FLOW_LABELS.get(raw)
        if label:
            return label
        lowered = raw.lower()
        if lowered.startswith("autonomous_evolution"):
            return "自进化"
    raw = _text(flow_type).strip() or _text(name).strip()
    return raw


# ---------------------------------------------------------------------------
# Small value helpers
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return ""
        return str(value)
    return ""


def _first(*values: Any) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, tuple, dict, set)) and not value:
            continue
        return value
    return None


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set)) else []


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return default
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return default
    return default


@lru_cache(maxsize=4096)
def _is_secret_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    for part in _SECRET_PARTS:
        if part in lowered:
            return True
    return False


def _iso_time(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (datetime, date)):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            return ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return ""
        seconds = float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    return _text(value).strip()


def _parse_iso(value: Any) -> float | None:
    text = _text(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _delta_ms(started: Any, finished: Any) -> float | None:
    start = _parse_iso(started)
    end = _parse_iso(finished)
    if start is None or end is None or end < start:
        return None
    return round((end - start) * 1000.0, 1)


def _one_line(value: Any, limit: int = MAX_SUMMARY) -> str:
    raw = _text(value)
    if not raw:
        return ""
    line = re.sub(r"\s+", " ", raw).strip()
    if not line:
        return ""
    if len(line) > limit:
        return line[: max(0, limit - 1)].rstrip() + "…"
    return line


def _clip(value: Any, limit: int = MAX_STRING) -> str:
    raw = _text(value)
    if len(raw) > limit:
        return raw[:limit]
    return raw


def _clean(value: Any, *, key: str = "", max_str: int = MAX_STRING, depth: int = 0,
           max_items: int = MAX_DETAIL_LIST) -> Any:
    """JSON-safe, redacted, bounded copy of a value."""
    if key and _is_secret_key(key):
        return "[REDACTED]"
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value[:max_str] if len(value) > max_str else value
    if isinstance(value, (datetime, date)):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            return ""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        if depth >= 6:
            return {"truncated": True}
        out: dict[str, Any] = {}
        for index, (item_key, item_value) in enumerate(value.items()):
            if index >= 60:
                out["truncated"] = True
                break
            name = str(item_key)
            out[name] = _clean(item_value, key=name, max_str=max_str, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        if depth >= 6:
            return []
        items = list(value)
        out = [_clean(item, key="", max_str=max_str, depth=depth + 1) for item in items[:max_items]]
        if len(items) > max_items:
            out.append({"truncated": True, "omitted_items": len(items) - max_items})
        return out
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _clean_str(value: Any, limit: int = MAX_STRING) -> str:
    cleaned = _clean(_text(value), max_str=limit)
    return cleaned if isinstance(cleaned, str) else ""


def _norm_flow_status(raw: Any) -> str:
    text = _text(raw).strip().lower()
    if not text:
        return ""
    if text in _DONE_WORDS:
        return "completed"
    if text in _FAILED_WORDS:
        return "failed"
    if text in _CANCELLED_WORDS:
        return "cancelled"
    return text


def _event_status(raw: Any, phase: str = "") -> str:
    text = _text(raw).strip().lower()
    if text:
        return text
    phase = _text(phase).strip().lower()
    if phase in ("finished", "complete", "completed"):
        return "completed"
    if phase in ("waiting", "retry_scheduled", "suspended"):
        return "waiting"
    if phase in ("started", "running", "dispatched"):
        return "running"
    return ""


def _event_error(output: Mapping[str, Any], row_error: Any, node_summary: Mapping[str, Any],
                 status: str, summary: str) -> str:
    semantic = output.get("semantic_output") if isinstance(output.get("semantic_output"), Mapping) else {}
    raw = _first(
        output.get("error"), row_error, node_summary.get("error"),
        semantic.get("error"), output.get("failure_class"), node_summary.get("failure_class"),
    )
    text = _clip(raw, MAX_STRING).strip()
    if text:
        return text
    if status in _FAILED_WORDS or status in ("failed", "error"):
        return _one_line(_first(summary, node_summary.get("headline"), "failed"), MAX_SUMMARY) or "failed"
    return ""


# ---------------------------------------------------------------------------
# Caches + loaders
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()
_RUN_LOG_CACHE: "OrderedDict[str, tuple[tuple[int, int, int], dict[str, Any]]]" = OrderedDict()
_FLOW_CACHE: "OrderedDict[str, tuple[tuple[int, int, int], dict[str, Any]]]" = OrderedDict()
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")


def _safe_id(value: Any) -> str:
    raw = _text(value).strip()
    if not raw or not _SAFE_ID.fullmatch(raw) or ".." in raw:
        return ""
    return raw


def _cache_get(cache: "OrderedDict[str, tuple[tuple[int, int, int], Any]]", key: str,
               sig: tuple[int, int, int]) -> Any | None:
    with _LOCK:
        entry = cache.get(key)
        if entry is not None and entry[0] == sig:
            cache.move_to_end(key)
            return entry[1]
    return None


def _cache_put(cache: "OrderedDict[str, tuple[tuple[int, int, int], Any]]", key: str,
               sig: tuple[int, int, int], value: Any) -> None:
    with _LOCK:
        cache[key] = (sig, value)
        cache.move_to_end(key)
        while len(cache) > CACHE_MAX:
            cache.popitem(last=False)


def _empty_run_log() -> dict[str, Any]:
    return {
        "events": [],
        "event_rows": [],
        "run_intake": None,
        "flow_plans": [],
        "job_terminals": [],
        "has_rows": False,
    }


def _compact_actions(raw: Any, *, max_str: int = MAX_STRING) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in _list(raw)[:MAX_ACTIONS]:
        if not isinstance(item, Mapping):
            continue
        action: dict[str, Any] = {}
        for key, value in item.items():
            name = str(key)
            if name == "screenshot":
                # Keep small screenshot descriptors/URLs; never inline large blobs.
                if isinstance(value, str) and len(value) > 2000:
                    continue
                action[name] = _clean(value, key=name, max_str=2000)
                continue
            action[name] = _clean(value, key=name, max_str=max_str)
        out.append(action)
    return out


def _compact_selected(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("id", "candidate_id", "event_type", "description", "reason",
                "goal_gaps", "success_criteria", "proposed_by", "expected_observation",
                "rollback", "evidence_contract"):
        if key in raw and raw.get(key) not in (None, "", [], {}):
            out[key] = _clean(raw.get(key), key=key)
    params = raw.get("parameters")
    if isinstance(params, Mapping):
        compact_params: dict[str, Any] = {}
        for key in ("plan_steps", "action", "round_number", "steps", "goal", "plan", "mode"):
            if key in params and params.get(key) not in (None, "", [], {}):
                compact_params[key] = _clean(params.get(key), key=key)
        if compact_params:
            out["parameters"] = compact_params
    return out


def _compact_semantic(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for name in _SEMANTIC_KEEP_KEYS:
        if name not in raw:
            continue
        value = raw.get(name)
        if name in _SEMANTIC_DROP_KEYS or value in (None, "", [], {}):
            continue
        if name == "selected":
            out[name] = _compact_selected(value)
        elif name == "flows":
            flows: list[dict[str, Any]] = []
            for item in _list(value)[:20]:
                if isinstance(item, Mapping):
                    flows.append({
                        "flow": _clean_str(item.get("flow"), 200),
                        "goal": _clean_str(item.get("goal"), 1000),
                        "acceptance": _clean(item.get("acceptance") or [], key="acceptance"),
                        "order": _int(item.get("order"), 0) if item.get("order") is not None else None,
                    })
                elif _text(item).strip():
                    flows.append({"flow": _clean_str(item, 200)})
            out[name] = flows
        else:
            out[name] = _clean(value, key=name, max_items=20)
    return out


def _compact_output(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        source = raw
    elif isinstance(raw, str) and raw.strip():
        source = {"text": raw}
    else:
        return {}
    out: dict[str, Any] = {}
    for key, value in source.items():
        name = str(key)
        if name in _OUTPUT_DROP_KEYS or name in _EXCERPT_DROP_KEYS:
            if name in ("actions", "approvals"):
                out[name] = _compact_actions(value)
            continue
        if name == "semantic_output":
            out[name] = _compact_semantic(value)
        elif name == "selected":
            out[name] = _compact_selected(value)
        elif value in (None, "", [], {}):
            continue
        else:
            out[name] = _clean(value, key=name, max_items=20)
        if len(out) >= 80:
            break
    return out


def _compact_event_row(row: Mapping[str, Any]) -> dict[str, Any]:
    attempt_raw = row.get("attempt")
    attempt: int | None
    if isinstance(attempt_raw, bool) or attempt_raw is None:
        attempt = None
    elif isinstance(attempt_raw, (int, float, str)):
        attempt = _int(attempt_raw, 0) or None
    else:
        attempt = None
    return {
        "kind": "event",
        "at": _iso_time(row.get("at")),
        "phase": _text(row.get("phase")).strip().lower(),
        "flow_id": _text(row.get("flow_id")).strip(),
        "flow_type": _text(row.get("flow_type")).strip(),
        "node_id": _text(row.get("node_id")).strip(),
        "event_id": _text(row.get("event_id")).strip(),
        "event_type": _text(row.get("event_type")).strip(),
        "attempt": attempt,
        "status": _text(row.get("status")).strip().lower(),
        "duration_ms": _float(row.get("duration_ms")),
        "error": _clean_str(row.get("error")),
        "output": _compact_output(row.get("output")),
    }


def compact_run_log_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Project raw run-log rows onto the compact structure used by the builder."""
    data = _empty_run_log()
    row_count = 0
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        row_count += 1
        kind = _text(row.get("kind")).strip().lower()
        if kind == "run_intake":
            if data["run_intake"] is None:
                intent = row.get("intent_contract") if isinstance(row.get("intent_contract"), Mapping) else {}
                contract: dict[str, Any] = {}
                for key in ("goal", "original_request", "precomputed_plan", "mode", "route",
                            "entry", "entry_flow", "entry_done", "web_conversation_id",
                            "web_message_id", "workstream_type", "execution_constraints",
                            "success_criteria", "report_policy", "scope"):
                    value = intent.get(key)
                    if value not in (None, "", [], {}):
                        contract[key] = _clean(value, key=key)
                flow_plan = row.get("flow_plan") if isinstance(row.get("flow_plan"), Mapping) else {}
                data["run_intake"] = {
                    "at": _iso_time(row.get("at")),
                    "job_id": _text(row.get("job_id")).strip(),
                    "flow_id": _text(row.get("flow_id")).strip(),
                    "message": _clean_str(row.get("message"), MAX_STRING),
                    "project_id": _text(row.get("project_id")).strip(),
                    "flow_plan": {
                        "name": _text(flow_plan.get("name")).strip(),
                        "version": _text(flow_plan.get("version")).strip(),
                    },
                    "intent_contract": contract,
                }
            continue
        if kind == "flow_plan":
            plan = row.get("flow_plan") if isinstance(row.get("flow_plan"), Mapping) else {}
            data["flow_plans"].append({
                "at": _iso_time(row.get("at")),
                "flow_id": _text(row.get("flow_id")).strip(),
                "name": _text(plan.get("name")).strip(),
                "version": _text(plan.get("version")).strip(),
                "reason": _text(row.get("reason")).strip(),
            })
            continue
        if kind == "job_terminal":
            data["job_terminals"].append({
                "at": _iso_time(row.get("at")),
                "flow_id": _text(row.get("flow_id")).strip(),
                "flow_type": _text(row.get("flow_type")).strip(),
                "status": _text(row.get("status")).strip().lower(),
                "error": _clean_str(row.get("error")),
            })
            continue
        if kind and kind != "event":
            continue
        if not (kind == "event" or row.get("node_id") or row.get("event_id") or row.get("event_type")):
            continue
        data["events"].append(_compact_event_row(row))
    data["event_rows"] = data["events"]
    data["has_rows"] = row_count > 0
    return data


def load_run_log_data(workspace: str | Path | None, job_id: Any) -> dict[str, Any]:
    """Load (and cache) the compact run log for one job; empty when absent."""
    safe_job = _safe_id(job_id)
    if not workspace or not safe_job:
        return _empty_run_log()
    path = Path(workspace) / "state" / "run_logs" / safe_job / "events.jsonl"
    try:
        stat = path.stat()
    except OSError:
        return _empty_run_log()
    if not path.is_file():
        return _empty_run_log()
    sig = (int(stat.st_mtime_ns), int(stat.st_size), int(getattr(stat, "st_ino", 0) or 0))
    key = str(path)
    cached = _cache_get(_RUN_LOG_CACHE, key, sig)
    if cached is not None:
        return cached
    rows: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(value, Mapping):
                    rows.append(dict(value))
    except OSError:
        rows = []
    data = compact_run_log_rows(rows)
    _cache_put(_RUN_LOG_CACHE, key, sig, data)
    return data


def _compact_node_summary(row: Any) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("event_id", "status", "headline", "outcome", "claims", "evidence_refs",
                "artifacts", "metrics", "started_at", "finished_at", "duration_ms",
                "attempt", "error", "summary", "message", "label", "next_event_candidates",
                "next_reason", "requires_human", "human_message", "event_type"):
        value = row.get(key)
        if value in (None, "", [], {}):
            continue
        out[key] = _clean(value, key=key)
    semantic = row.get("semantic_output")
    if isinstance(semantic, Mapping) and semantic:
        out["semantic_output"] = _compact_semantic(semantic)
    return out


def _compact_node_output(row: Any) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("ok", "status", "answer", "message", "text", "summary", "error",
                "session_id", "chat_session_id", "plan", "steps", "goal", "route",
                "reason", "evidence_refs", "claims", "artifacts", "metrics", "verified",
                "action_count", "audit_count", "delivered", "web_visible", "accepted",
                "suppressed", "next_event_candidates", "acceptance_criteria", "flows",
                "files", "path", "profile", "model_calls", "enabled"):
        value = row.get(key)
        if value in (None, "", [], {}):
            continue
        if key == "actions":
            continue
        out[key] = _clean(value, key=key)
    if "actions" in row:
        out["actions"] = _compact_actions(row.get("actions"))
    semantic = row.get("semantic_output")
    if isinstance(semantic, Mapping) and semantic:
        out["semantic_output"] = _compact_semantic(semantic)
    return out


def compact_flow(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only the flow-file fields the projection consumes."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {
        "_compact": True,
        "flow_id": _text(raw.get("flow_id")).strip(),
        "flow_type": _text(raw.get("flow_type")).strip(),
        "status": _text(raw.get("status")).strip().lower(),
        "definition_version": _text(_first(raw.get("definition_version"), raw.get("version"))).strip(),
        "started_at": _iso_time(raw.get("started_at")),
        "finished_at": _iso_time(raw.get("finished_at")),
        "duration_ms": _float(raw.get("duration_ms")),
        "created_at": _iso_time(raw.get("created_at")),
        "updated_at": _iso_time(raw.get("updated_at")),
        "selected_route": _text(raw.get("selected_route")).strip(),
        "title": _clean_str(raw.get("title"), 500),
        "error": _clean_str(raw.get("error")),
        "current_event_id": _text(raw.get("current_event_id")).strip(),
        "completed_node_ids": [_text(x) for x in _list(raw.get("completed_node_ids"))[:MAX_FLOW_EVENTS] if _text(x)],
        "failed_node_ids": [_text(x) for x in _list(raw.get("failed_node_ids"))[:MAX_FLOW_EVENTS] if _text(x)],
        "skipped_node_ids": [_text(x) for x in _list(raw.get("skipped_node_ids"))[:MAX_FLOW_EVENTS] if _text(x)],
        "ready_node_ids": [_text(x) for x in _list(raw.get("ready_node_ids"))[:MAX_FLOW_EVENTS] if _text(x)],
        "node_event_ids": {
            _text(k): _text(v) for k, v in _mapping(raw.get("node_event_ids")).items()
        },
        "node_summaries": {},
        "node_outputs": {},
    }
    summaries = raw.get("node_summaries")
    if isinstance(summaries, Mapping):
        for node_id, row in list(summaries.items())[:MAX_FLOW_EVENTS]:
            compact = _compact_node_summary(row)
            if compact:
                out["node_summaries"][_text(node_id)] = compact
    outputs = raw.get("node_outputs")
    if isinstance(outputs, Mapping):
        for node_id, row in list(outputs.items())[:MAX_FLOW_EVENTS]:
            compact = _compact_node_output(row)
            if compact:
                out["node_outputs"][_text(node_id)] = compact
    return out


def load_flow_enrichment(workspace: str | Path | None, flow_id: Any, *,
                         raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load one flow file (compact, cached); ``raw`` compacts a supplied state."""
    if isinstance(raw, Mapping):
        if raw.get("_compact") is True:
            return dict(raw)
        return compact_flow(raw)
    safe_flow = _safe_id(flow_id)
    if not workspace or not safe_flow:
        return {}
    path = Path(workspace) / "state" / "event_flows" / f"{safe_flow}.json"
    try:
        stat = path.stat()
    except OSError:
        return {}
    if not path.is_file():
        return {}
    sig = (int(stat.st_mtime_ns), int(stat.st_size), int(getattr(stat, "st_ino", 0) or 0))
    key = str(path)
    cached = _cache_get(_FLOW_CACHE, key, sig)
    if cached is not None:
        return cached
    try:
        loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, TypeError, ValueError):
        return {}
    enrichment = compact_flow(loaded) if isinstance(loaded, Mapping) else {}
    if enrichment:
        _cache_put(_FLOW_CACHE, key, sig, enrichment)
    return enrichment


def discover_flow_enrichments(workspace: str | Path | None, job_id: Any) -> dict[str, dict[str, Any]]:
    """Best-effort discovery of flow files whose ``task_id`` is ``job_id``.

    Only used when the job's run log is absent; scans the small JSON headers
    first so a real workspace is never fully parsed during normal projection.
    """
    safe_job = _safe_id(job_id)
    if not workspace or not safe_job:
        return {}
    flows_dir = Path(workspace) / "state" / "event_flows"
    try:
        paths = sorted(flows_dir.glob("*.json"))
    except OSError:
        return {}
    found: dict[str, dict[str, Any]] = {}
    token = f'"{safe_job}"'
    for path in paths[:4000]:
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                head = handle.read(8192)
        except OSError:
            continue
        if token not in head:
            continue
        matched = False
        for pattern in (r'"task_id"\s*:\s*"([^"]+)"', r'"job_id"\s*:\s*"([^"]+)"'):
            match = re.search(pattern, head)
            if match and match.group(1) == safe_job:
                matched = True
                break
        if not matched:
            continue
        enrichment = load_flow_enrichment(workspace, path.stem)
        if enrichment:
            found[path.stem] = enrichment
    return found


# ---------------------------------------------------------------------------
# Event merging + extraction
# ---------------------------------------------------------------------------

def _split_flow_key(row: Mapping[str, Any], job: Mapping[str, Any]) -> tuple[str, str]:
    flow_id = _text(row.get("flow_id")).strip()
    flow_type = _text(row.get("flow_type")).strip()
    if not flow_id and not flow_type:
        flow_id = _text(job.get("flow_id")).strip()
        flow_type = _text(job.get("flow_type")).strip()
    return flow_id, flow_type


def _group_events(rows: list[dict[str, Any]], job: Mapping[str, Any]) -> "OrderedDict[str, dict[str, Any]]":
    groups: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for index, row in enumerate(rows):
        flow_id, flow_type = _split_flow_key(row, job)
        key = flow_id or (f"type:{flow_type}" if flow_type else "__default__")
        group = groups.get(key)
        if group is None:
            group = {
                "key": key,
                "flow_id": flow_id,
                "flow_type": flow_type,
                "rows": [],
                "first_index": index,
            }
            groups[key] = group
        elif not group["flow_type"] and flow_type:
            group["flow_type"] = flow_type
        group["rows"].append(row)
    return groups


def _is_internal_flow(flow_id: str, flow_type: str, rows: list[dict[str, Any]] | None = None) -> bool:
    fid = (flow_id or "").strip().lower()
    ftype = (flow_type or "").strip().lower()
    if ftype == "lifecycle_notification" or "lifecycle_notification" in ftype:
        return True
    if fid.startswith("notify_job_") or fid.startswith("notify_"):
        return True
    if not ftype and fid == "lifecycle_notification":
        return True
    if not ftype and rows and all(
            _text(row.get("event_type")).strip() in ("notification.lifecycle_compose",
                                                      "notification.lifecycle_critic")
            for row in rows):
        return True
    return False


def _merge_event_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge started/finished (and waiting/retry) rows per event_id."""
    merged: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for index, row in enumerate(rows):
        event_id = _text(row.get("event_id")).strip()
        key = event_id or f"__row_{index}"
        item = merged.get(key)
        if item is None:
            item = {"event_id": event_id, "rows": [], "first_index": index}
            merged[key] = item
        item["rows"].append(row)
    out: list[dict[str, Any]] = []
    for index, (key, item) in enumerate(merged.items()):
        event_rows = item["rows"]
        attempt_values = []
        for row in event_rows:
            value = row.get("attempt")
            if isinstance(value, bool) or value is None:
                continue
            parsed = _int(value, 0)
            if parsed > 0:
                attempt_values.append(parsed)
        final_attempt = max(attempt_values) if attempt_values else 1
        active_rows = [row for row in event_rows
                       if _int(row.get("attempt"), 1) == final_attempt or not attempt_values]
        if not active_rows:
            active_rows = event_rows
        first = active_rows[0]
        last = active_rows[-1]
        finished = None
        for row in reversed(active_rows):
            if _text(row.get("phase")).strip().lower() == "finished":
                finished = row
                break
        primary = finished or last
        started_row = first
        for row in active_rows:
            if _text(row.get("phase")).strip().lower() == "started":
                started_row = row
                break
        phase = _text(primary.get("phase")).strip().lower()
        status = _event_status(primary.get("status"), phase)
        if not status:
            for row in reversed(active_rows):
                status = _event_status(row.get("status"), row.get("phase"))
                if status:
                    break
        attempt = final_attempt if attempt_values else None
        duration = _float(finished.get("duration_ms")) if finished else None
        if duration is None:
            for row in reversed(active_rows):
                candidate = _float(row.get("duration_ms"))
                if candidate is not None:
                    duration = candidate
                    break
        output = primary.get("output") if isinstance(primary.get("output"), Mapping) else {}
        event_type = _text(_first(primary.get("event_type"), first.get("event_type"))).strip()
        node_id = _text(_first(primary.get("node_id"), first.get("node_id"))).strip()
        out.append({
            "event_id": _text(item.get("event_id")).strip(),
            "event_type": event_type,
            "node_id": node_id,
            "flow_id": _text(_first(primary.get("flow_id"), first.get("flow_id"))).strip(),
            "flow_type": _text(_first(primary.get("flow_type"), first.get("flow_type"))).strip(),
            "phase": phase,
            "status": status,
            "started_at": _iso_time(_first(started_row.get("at"), first.get("at"))),
            "finished_at": _iso_time(finished.get("at")) if finished else "",
            "duration_ms": duration,
            "attempt": attempt,
            "output": output,
            "error": _clean_str(_first(primary.get("error"), last.get("error"))),
            "first_index": item["first_index"],
        })
    return out


def _find_node_summary(summaries: Mapping[str, Any], node_id: str, event_id: str) -> dict[str, Any]:
    if node_id and isinstance(summaries.get(node_id), Mapping):
        return dict(summaries[node_id])
    if event_id:
        for row in summaries.values():
            if isinstance(row, Mapping) and _text(row.get("event_id")) == event_id:
                return dict(row)
    return {}


def _candidate_goals(*sources: Any) -> list[str]:
    goals: list[str] = []
    for source in sources:
        for item in _list(source):
            if isinstance(item, Mapping):
                goal = _text(_first(item.get("goal"), item.get("objective"), item.get("next_goal"))).strip()
            else:
                goal = _text(item).strip()
            if goal and goal not in goals:
                goals.append(_one_line(goal, 400))
            if len(goals) >= 20:
                return goals
    return goals


def _acceptance_from_semantic(semantic: Mapping[str, Any]) -> list[str]:
    flows = _list(semantic.get("flows"))
    for flow in flows:
        if not isinstance(flow, Mapping):
            continue
        acceptance = [(_one_line(item, 400)) for item in _list(flow.get("acceptance")) if _text(item).strip()]
        if acceptance:
            return acceptance
        goal = _text(flow.get("goal")).strip()
        if goal:
            return [_one_line(goal, 400)]
    criteria = [_one_line(item, 400) for item in _list(semantic.get("acceptance_criteria")) if _text(item).strip()]
    return criteria


def _round_plan_steps(output: Mapping[str, Any]) -> list[str]:
    semantic = _mapping(output.get("semantic_output"))
    steps = _acceptance_from_semantic(semantic)
    if steps:
        return steps
    steps = [_one_line(item, 400) for item in _list(semantic.get("plan")) if _text(item).strip()]
    return steps


def _plan_propose_steps(output: Mapping[str, Any], ns_semantic: Mapping[str, Any] | None = None) -> list[str]:
    for semantic in (_mapping(output.get("semantic_output")), _mapping(ns_semantic)):
        selected = _mapping(semantic.get("selected"))
        params = _mapping(selected.get("parameters"))
        steps = [_one_line(item, 400) for item in _list(params.get("plan_steps")) if _text(item).strip()]
        if steps:
            return steps
        steps = [_one_line(item, 400) for item in _list(params.get("steps") or params.get("plan")) if _text(item).strip()]
        if steps:
            return steps
    return []


def _normalise_action_fallback(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    out = _clean(dict(raw), key="") or {}
    return out if isinstance(out, dict) and out else None


def _extract_event(merged: Mapping[str, Any], *, node_summary: Mapping[str, Any],
                   node_output: Mapping[str, Any], cua: Mapping[str, Any] | None,
                   normalise_action: Callable[[Any], dict[str, Any] | None]) -> dict[str, Any]:
    event_type = _text(merged.get("event_type")).strip()
    node_id = _text(merged.get("node_id")).strip()
    event_id = _text(merged.get("event_id")).strip()
    status = _event_status(merged.get("status"), merged.get("phase"))
    output = _mapping(merged.get("output"))
    ns = dict(node_summary or {})
    node_out = dict(node_output or {})
    if not output and node_out:
        output = dict(node_out)
    if not output and isinstance(ns.get("semantic_output"), Mapping):
        output = {"semantic_output": ns["semantic_output"]}
    semantic = _mapping(output.get("semantic_output"))
    ns_semantic = _mapping(ns.get("semantic_output"))
    ns_out = _mapping(ns.get("output"))

    def first_value(*keys: str) -> Any:
        for key in keys:
            for source in (output, semantic, node_out, ns_semantic, ns, ns_out):
                if not isinstance(source, Mapping):
                    continue
                value = source.get(key)
                if value not in (None, "", [], {}):
                    return value
        return None

    headline = _clip(_first(ns.get("headline"), output.get("headline"), semantic.get("headline")), MAX_STRING)
    outcome = _clip(_first(ns.get("outcome"), output.get("outcome"), semantic.get("outcome")), MAX_STRING)
    claims = _clean(_first(ns.get("claims"), output.get("claims"), semantic.get("claims"),
                           node_out.get("claims")) or [], key="claims")
    evidence_refs = _clean(_first(ns.get("evidence_refs"), output.get("evidence_refs"),
                                  semantic.get("evidence_refs"), node_out.get("evidence_refs")) or [],
                           key="evidence_refs")
    artifacts = _clean(_first(ns.get("artifacts"), output.get("artifacts"), semantic.get("artifacts"),
                              node_out.get("artifacts")) or [], key="artifacts")
    metrics_raw = _first(ns.get("metrics"), output.get("metrics"), semantic.get("metrics"),
                         node_out.get("metrics"))
    metrics = _clean(metrics_raw, key="metrics") if isinstance(metrics_raw, Mapping) and metrics_raw else {}

    started_at = _iso_time(_first(merged.get("started_at"), ns.get("started_at")))
    finished_at = _iso_time(_first(merged.get("finished_at"), ns.get("finished_at")))
    duration_ms = _float(merged.get("duration_ms"))
    if duration_ms is None:
        duration_ms = _float(ns.get("duration_ms"))
    if duration_ms is None:
        duration_ms = _delta_ms(started_at, finished_at)
    attempt = merged.get("attempt")
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt <= 0:
        attempt = _int(_first(ns.get("attempt"), 1), 1) or 1

    detail: dict[str, Any] = {}

    def put(key: str, value: Any, *, max_str: int = MAX_STRING, allow_empty: bool = False) -> None:
        if isinstance(value, str):
            text = value[:max_str]
            if text or allow_empty:
                detail[key] = text
            return
        if isinstance(value, Mapping):
            if value:
                detail[key] = _clean(value, key=key, max_str=max_str)
            return
        if isinstance(value, (list, tuple)):
            items = _clean(list(value), key=key, max_str=max_str)
            if items:
                detail[key] = items
            return
        if value is not None:
            detail[key] = value

    # --- type-specific extraction -----------------------------------------
    answer = _text(_first(output.get("answer"), semantic.get("answer"), node_out.get("answer"),
                          ns_semantic.get("answer"))).strip()
    message = _text(_first(output.get("message"), output.get("text"), semantic.get("message"),
                           semantic.get("text"), node_out.get("message"), node_out.get("text"))).strip()
    actions: list[dict[str, Any]] = []
    approvals: list[dict[str, Any]] = []
    session_id = _text(_first(output.get("session_id"), semantic.get("session_id"),
                              node_out.get("session_id"), node_out.get("chat_session_id"))).strip()

    if event_type == "computer_use.run":
        raw_actions = None
        for source in (output, node_out, semantic):
            candidate = source.get("actions") if isinstance(source, Mapping) else None
            if isinstance(candidate, list) and candidate:
                raw_actions = candidate
                break
        if raw_actions is None and cua:
            candidate = cua.get("actions")
            if isinstance(candidate, list) and candidate:
                raw_actions = candidate
        for item in _list(raw_actions)[:MAX_ACTIONS]:
            normalised = normalise_action(item) if callable(normalise_action) else None
            if not isinstance(normalised, Mapping):
                normalised = _normalise_action_fallback(item)
            if normalised:
                actions.append(_clean(dict(normalised), key="actions"))
        if cua:
            if not session_id:
                session_id = _text(cua.get("session_id")).strip()
            for item in _list(cua.get("approvals"))[:MAX_ACTIONS]:
                normalised = normalise_action(item) if callable(normalise_action) else None
                if not isinstance(normalised, Mapping):
                    normalised = _normalise_action_fallback(item)
                if normalised:
                    approvals.append(_clean(dict(normalised), key="approvals"))
        if not approvals:
            # Derive pending approvals from the actions themselves when the
            # record carries no legacy ``cua`` block (same rule as bubble_view).
            for action in actions:
                action_status = _text(action.get("status")).strip().lower()
                decision = _text(action.get("decision")).strip().lower()
                decided = action.get("decided_at") not in (None, "", 0)
                if (decision in _PENDING_DECISIONS and not decided) or (
                        action_status in _PENDING_STATUSES and not decided):
                    approvals.append(action)
    if event_type in ("supervise.round_plan",):
        goal = _text(_first(semantic.get("goal"), output.get("goal"), ns_semantic.get("goal"))).strip()
        acceptance = _acceptance_from_semantic(semantic)
        if not acceptance:
            acceptance = _acceptance_from_semantic(ns_semantic)
        round_flows = []
        for item in _list(_first(semantic.get("flows"), ns_semantic.get("flows"))):
            if isinstance(item, Mapping):
                name = _text(item.get("flow")).strip()
            else:
                name = _text(item).strip()
            if name and name not in round_flows:
                round_flows.append(name)
        if goal:
            put("goal", _clip(goal, MAX_GOAL))
        if acceptance:
            put("steps", acceptance)
            put("acceptance", acceptance)
        if round_flows:
            put("flows", round_flows)
    elif event_type == "project.plan_propose":
        plan_steps = _plan_propose_steps(output, ns_semantic)
        selected = _mapping(semantic.get("selected"))
        params = _mapping(selected.get("parameters"))
        selected_goal = _text(_first(selected.get("description"), params.get("action"),
                                     selected.get("reason"))).strip()
        if plan_steps:
            put("plan", plan_steps)
        if selected_goal:
            put("goal", _clip(selected_goal, MAX_GOAL))
        selected_reason = _text(selected.get("reason")).strip()
        if selected_reason:
            put("reason", _clip(selected_reason, MAX_STRING))
    elif event_type == "core.route_next":
        route = _text(_first(semantic.get("primary_route"), output.get("primary_route"),
                             semantic.get("route"), output.get("route"))).strip()
        reason = _text(_first(semantic.get("reason"), output.get("reason"), ns.get("next_reason"))).strip()
        next_goals = _candidate_goals(
            semantic.get("next_event_candidates"), output.get("next_event_candidates"),
            ns.get("next_event_candidates"), node_out.get("next_event_candidates"),
        )
        if route:
            put("route", route)
        if reason:
            put("reason", _clip(reason, MAX_STRING))
        if next_goals:
            put("next_goals", next_goals)
    # generic plan / goal / steps / route / reason / next goals
    if "plan" not in detail:
        plan = []
        for source in (output, semantic, node_out, ns_semantic):
            if not isinstance(source, Mapping):
                continue
            for key in ("plan", "steps"):
                values = [_one_line(item, 400) for item in _list(source.get(key)) if _text(item).strip()]
                if values:
                    plan = values
                    break
            if plan:
                break
        if plan:
            put("plan", plan)
    if "goal" not in detail:
        goal_val = _first(output.get("goal"), semantic.get("goal"), node_out.get("goal"),
                          ns_semantic.get("goal"), ns.get("goal"))
        if isinstance(goal_val, (list, tuple)):
            goal_text = "；".join(_one_line(item, 400) for item in goal_val if _text(item).strip())
        else:
            goal_text = _text(goal_val)
        if goal_text.strip():
            put("goal", _clip(goal_text.strip(), MAX_GOAL))
    if "steps" not in detail:
        raw_steps = _first(output.get("steps"), semantic.get("steps"), node_out.get("steps"),
                           ns_semantic.get("steps"))
        if isinstance(raw_steps, list):
            steps = [_one_line(item, 400) for item in raw_steps if _text(item).strip()]
            if steps:
                put("steps", steps)
    if "route" not in detail:
        route_val = _text(_first(output.get("primary_route"), semantic.get("primary_route"))).strip()
        if route_val:
            put("route", route_val)
    if "reason" not in detail:
        reason_val = _text(_first(output.get("reason"), semantic.get("reason"))).strip()
        if reason_val and event_type in ("supervise.route_dispatch", "supervise.route_plan",
                                         "cycle.report_decision"):
            put("reason", _clip(reason_val, MAX_STRING))
    if "next_goals" not in detail:
        goals = _candidate_goals(semantic.get("next_event_candidates"),
                                 output.get("next_event_candidates"),
                                 ns.get("next_event_candidates"),
                                 node_out.get("next_event_candidates"))
        if goals:
            put("next_goals", goals)

    if answer:
        put("answer", answer)
    if message:
        put("text", message)
    elif answer and event_type in ("interaction.entry_reply", "computer_use.compose",
                                   "presentation.message_compose", "computer_use.run"):
        # Prefer text only when a distinct message exists; answer already covers it.
        pass

    if session_id:
        put("cua_session_id", _clip(session_id, 200))
    if actions:
        put("actions", actions)
    if approvals:
        put("approvals", approvals)

    summary_candidates = [
        ns.get("headline"),
        output.get("summary"),
        semantic.get("summary"),
    ]
    summary = ""
    for candidate in summary_candidates:
        line = _one_line(candidate, MAX_SUMMARY)
        if line:
            summary = line
            break
    if not summary:
        route_reason = _text(_first(detail.get("reason"), semantic.get("reason"),
                                    output.get("reason"))).strip()
        if route_reason:
            summary = _one_line(route_reason, MAX_SUMMARY)
    if not summary:
        for list_key in ("plan", "steps"):
            values = detail.get(list_key)
            if isinstance(values, list) and values:
                summary = _one_line(values[0], MAX_SUMMARY)
                break
    if not summary:
        for candidate in (answer, message, ns.get("outcome"), output.get("outcome")):
            line = _one_line(candidate, MAX_ANSWER_SUMMARY)
            if line:
                summary = line
                break
    if not summary:
        summary = _one_line(_first(output.get("error"), merged.get("error"), ns.get("error")),
                            MAX_SUMMARY)
    if summary and "summary" not in detail:
        put("summary", summary)

    error = _event_error(output, merged.get("error"), ns, status, summary)
    if error:
        put("error", error)

    if headline:
        detail["headline"] = headline
    if outcome:
        detail["outcome"] = outcome
    if claims:
        detail["claims"] = claims
    if evidence_refs:
        detail["evidence_refs"] = evidence_refs
    if artifacts:
        detail["artifacts"] = artifacts
    if metrics:
        detail["metrics"] = metrics

    excerpt_source = output or node_out or ns_semantic or ns_out
    excerpt = _output_excerpt(excerpt_source)
    if excerpt:
        detail["output_excerpt"] = excerpt

    # Keep a stable, readable key order.
    ordered: dict[str, Any] = {}
    for key in ("headline", "outcome", "summary", "claims", "plan", "steps", "goal",
                "answer", "text", "route", "reason", "next_goals", "actions",
                "approvals", "cua_session_id", "error", "artifacts", "evidence_refs",
                "metrics", "output_excerpt", "acceptance", "flows"):
        if key in detail and detail[key] not in (None, "", [], {}):
            ordered[key] = detail[key]
    for key, value in detail.items():
        if key not in ordered and value not in (None, "", [], {}):
            ordered[key] = value

    event_type_out = event_type or node_id
    label = event_label(event_type_out) if event_type_out else "事件"
    if not label:
        label = event_type_out or node_id or "事件"
    return {
        "event_id": event_id or f"event-{_int(merged.get('first_index'), 0)}",
        "event_type": event_type,
        "node_id": node_id,
        "label": label,
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "attempt": attempt,
        "summary": summary,
        "error": error,
        "detail": ordered,
    }


def _output_excerpt(output: Any) -> str:
    if not output:
        return ""
    if isinstance(output, Mapping):
        filtered: dict[str, Any] = {}
        for key, value in output.items():
            name = str(key)
            if name in _EXCERPT_DROP_KEYS:
                continue
            if value in (None, "", [], {}):
                continue
            filtered[name] = _clean(value, key=name, max_str=MAX_EXCERPT)
        if not filtered:
            return ""
        try:
            text = json.dumps(filtered, ensure_ascii=False, sort_keys=False,
                              separators=(",", ":"), default=str, allow_nan=False)
        except (TypeError, ValueError):
            text = str(filtered)
    else:
        text = _text(output)
    text = text.strip()
    if not text:
        return ""
    if len(text) > MAX_EXCERPT:
        return text[: MAX_EXCERPT - 1] + "…"
    return text


# ---------------------------------------------------------------------------
# Flow boxes
# ---------------------------------------------------------------------------

def _flow_timing(events: list[dict[str, Any]], enrichment: Mapping[str, Any],
                 status: str, terminal_at: str = "") -> tuple[str, str, float | None]:
    """Flow-file top-level timing when present, else run_log event timing."""
    starts = [event.get("started_at") for event in events if event.get("started_at")]
    finishes = [event.get("finished_at") for event in events if event.get("finished_at")]
    running = status in _RUNNING_WORDS or (status == "suspended" and not finishes)
    started = _iso_time(enrichment.get("started_at")) or ""
    if not started and starts:
        started = min(starts, key=lambda v: _parse_iso(v) or 0.0)
    finished = _iso_time(enrichment.get("finished_at")) or ""
    if not finished and not running:
        if finishes:
            finished = max(finishes, key=lambda v: _parse_iso(v) or 0.0)
        elif terminal_at:
            finished = terminal_at
    duration = _float(enrichment.get("duration_ms"))
    if duration is None and started and finished:
        duration = _delta_ms(started, finished)
    if duration is None and terminal_at and started and not finished and not running:
        duration = _delta_ms(started, terminal_at)
    return started, finished, duration


def _flow_status(enrichment: Mapping[str, Any], events: list[dict[str, Any]],
                 terminal: Mapping[str, Any] | None, job_status: str) -> str:
    raw = _first(enrichment.get("status"), (terminal or {}).get("status"))
    if _text(raw).strip():
        return _norm_flow_status(raw)
    statuses = [event.get("status") for event in events]
    if any(value in _RUNNING_WORDS for value in statuses):
        return "running"
    if any(value in _FAILED_WORDS for value in statuses):
        return "failed"
    if any(value in _CANCELLED_WORDS for value in statuses):
        return "cancelled"
    if events:
        return "completed"
    if _text(job_status).strip():
        return _norm_flow_status(job_status)
    return ""


def _build_event_rows(merged: list[dict[str, Any]], enrichment: Mapping[str, Any],
                      *, cua: Mapping[str, Any] | None,
                      normalise_action: Callable[[Any], dict[str, Any] | None]) -> list[dict[str, Any]]:
    summaries = _mapping(enrichment.get("node_summaries"))
    outputs = _mapping(enrichment.get("node_outputs"))
    rows: list[dict[str, Any]] = []
    for item in merged[:MAX_FLOW_EVENTS]:
        node_id = _text(item.get("node_id")).strip()
        event_id = _text(item.get("event_id")).strip()
        ns = _find_node_summary(summaries, node_id, event_id)
        node_out = _mapping(outputs.get(node_id)) if node_id else {}
        rows.append(_extract_event(item, node_summary=ns, node_output=node_out,
                                   cua=cua, normalise_action=normalise_action))
    return rows


def _box_name(fid: str, ftype: str, plan_row: Mapping[str, Any] | None,
              enrichment: Mapping[str, Any]) -> tuple[str, str]:
    planned_name = _text((plan_row or {}).get("name")).strip()
    en_type = _text(enrichment.get("flow_type")).strip()
    flow_type = ftype or en_type or planned_name or fid
    name = planned_name or en_type or flow_type or fid or "flow"
    return name, flow_type


def _build_flow_box(*, flow_id: str, flow_type: str, name: str, enrichment: Mapping[str, Any],
                    plan_row: Mapping[str, Any] | None, merged: list[dict[str, Any]],
                    terminal: Mapping[str, Any] | None, job_status: str, planned: bool,
                    cua: Mapping[str, Any] | None,
                    normalise_action: Callable[[Any], dict[str, Any] | None],
                    internal: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    events = _build_event_rows(merged, enrichment, cua=cua, normalise_action=normalise_action)
    status = _flow_status(enrichment, merged, terminal, job_status)
    started, finished, duration = _flow_timing(
        merged, enrichment, status, terminal_at=_text((terminal or {}).get("at")))
    version = _text(_first(enrichment.get("definition_version"),
                           (plan_row or {}).get("version"))).strip()
    box: dict[str, Any] = {
        "flow_id": flow_id,
        "name": name,
        "flow_type": flow_type,
        "version": version,
        "label": flow_label(flow_type or name, name),
        "status": status,
        "started_at": started,
        "finished_at": finished,
        "duration_ms": duration,
        "planned": bool(planned),
        "event_count": len(events),
        "events": events,
    }
    if internal:
        box["user_visible"] = False
    return box, events


# ---------------------------------------------------------------------------
# Plan blocks
# ---------------------------------------------------------------------------

def _join_flows(flows: Iterable[str]) -> str:
    return ", ".join([flow for flow in flows if flow])


_SHORT_USER_FLOWS = {"direct_answer", "computer_use", "quick_action"}


def _plan_text(kind: str, flows: list[str], goal: str, steps: list[str]) -> str:
    """Plan headline (single source for entry/round).

    Steps are rendered as a list by the UI, so they are not repeated in text.
    For direct_answer / computer_use / quick_action the goal simply echoes the
    user's request (already shown in the user bubble), so a step-less entry
    plan only says which flow is called; iteration plans keep the real goal.
    """
    if kind == "entry":
        base = f"本轮计划：调用 flow {_join_flows(flows)}" if flows else "本轮计划"
    else:
        base = f"下一轮计划：调用 flow {_join_flows(flows)}" if flows else "下一轮计划"
    parts = [base]
    short_user_flow = bool(flows) and all(f in _SHORT_USER_FLOWS for f in flows)
    if goal and not (kind == "entry" and not steps and short_user_flow):
        parts.append(f"目标：{goal}")
    return "；".join(parts)[:1200]


def _route_text(route: str, current_name: str, flows: list[str], reason: str,
                next_goals: list[str]) -> str:
    """Decision headline only; reason/goals/flows are structured fields shown by the UI."""
    lowered = route.strip().lower()
    if lowered == "continue":
        return "决定：继续（continue）"
    if lowered == "complete":
        return "决定：完成（complete）"
    if route:
        return f"决定：{route}"
    return "决定：下一步"


def _plan_block(*, at: str, kind: str, title: str, text: str, steps: list[str],
                flows: list[str], route: str = "", reason: str = "",
                goal: str = "", next_goals: list[str] | None = None) -> dict[str, Any]:
    goals = [goal[:400] for goal in (next_goals or []) if goal]
    return {
        "at": at,
        "kind": kind,
        "title": title,
        "text": text,
        "steps": steps,
        "flows": flows,
        "route": route,
        "reason": reason,
        "goal": goal,
        "next_goals": goals,
    }


def _intent_goal(intent: Mapping[str, Any], run_intake: Mapping[str, Any] | None,
                 job: Mapping[str, Any]) -> str:
    """Goal from the intent contract only (goal, then original_request)."""
    for source in (intent, (run_intake or {}).get("intent_contract") or {},
                   job.get("intent_contract") or {}):
        if not isinstance(source, Mapping):
            continue
        goal = source.get("goal")
        if isinstance(goal, (list, tuple)):
            text = "；".join(_one_line(item, 400) for item in goal if _text(item).strip())
        else:
            text = _text(goal).strip()
        if text:
            return text[:MAX_GOAL]
        original = _text(source.get("original_request")).strip()
        if original:
            return original[:MAX_GOAL]
    return ""


def _fallback_goal(run_intake: Mapping[str, Any] | None, job: Mapping[str, Any],
                   round_goal: str = "") -> str:
    if round_goal:
        return round_goal[:MAX_GOAL]
    for source in (run_intake or {}, job):
        if not isinstance(source, Mapping):
            continue
        for key in ("message", "request", "original_request", "title"):
            text = _text(source.get(key)).strip()
            if text:
                return text[:MAX_GOAL]
    return ""


def _precomputed_steps(intent: Mapping[str, Any], run_intake: Mapping[str, Any] | None,
                       job: Mapping[str, Any]) -> list[str]:
    for source in (intent, (run_intake or {}).get("intent_contract") or {},
                   job.get("intent_contract") or {}):
        if not isinstance(source, Mapping):
            continue
        plan = source.get("precomputed_plan")
        if isinstance(plan, Mapping):
            steps = plan.get("steps")
            if isinstance(steps, list) and steps:
                return [_one_line(item, 400) for item in steps if _text(item).strip()]
            action = _text(plan.get("action")).strip()
            if action:
                return [_one_line(action, 400)]
        elif isinstance(plan, list) and plan:
            return [_one_line(item, 400) for item in plan if _text(item).strip()]
        elif isinstance(plan, str) and plan.strip():
            return [_one_line(plan, 400)]
    return []


def _is_iteration_like(names: Iterable[str]) -> bool:
    for name in names:
        lowered = _text(name).strip().lower()
        if lowered in ("direct", "direct_answer", "computer_use", "chat", "answer"):
            continue
        if lowered:
            return True
    return False


def _find_merged_event(merged: list[dict[str, Any]], event_type: str) -> dict[str, Any] | None:
    found = None
    for item in merged:
        if _text(item.get("event_type")).strip() != event_type:
            continue
        if found is None or _text(item.get("phase")).strip().lower() == "finished":
            found = item
    return found


def _find_route_event(merged: list[dict[str, Any]]) -> dict[str, Any] | None:
    found = None
    for item in merged:
        if _text(item.get("event_type")).strip() == "core.route_next":
            if found is None or _text(item.get("phase")).strip().lower() == "finished":
                found = item
    return found


def _event_node_summary(enrichment: Mapping[str, Any], merged: Mapping[str, Any]) -> dict[str, Any]:
    return _find_node_summary(_mapping(enrichment.get("node_summaries")),
                              _text(merged.get("node_id")).strip(),
                              _text(merged.get("event_id")).strip())


def _route_block_for(*, merged: list[dict[str, Any]], enrichment: Mapping[str, Any],
                     box: Mapping[str, Any], next_name: str) -> dict[str, Any] | None:
    route_event = _find_route_event(merged)
    output = _mapping((route_event or {}).get("output"))
    semantic = _mapping(output.get("semantic_output"))
    route = _text(_first(semantic.get("primary_route"), output.get("primary_route"))).strip()
    reason = _text(_first(semantic.get("reason"), output.get("reason"))).strip()
    next_goals: list[str] = []
    if route_event is not None:
        ns = _event_node_summary(enrichment, route_event)
        next_goals = _candidate_goals(
            semantic.get("next_event_candidates"), output.get("next_event_candidates"),
            ns.get("next_event_candidates"),
        )
        if not reason:
            reason = _text(ns.get("next_reason")).strip()
    if route_event is None:
        selected = _text(enrichment.get("selected_route")).strip()
        if not selected:
            return None
        route = selected
        reason = ""
        next_goals = []
    if not route and not reason and not next_goals:
        return None
    lowered = route.lower()
    following = bool(next_name)
    if lowered == "continue":
        flows = [next_name] if following else ([box.get("name")] if box.get("name") else [])
    else:
        flows = [next_name] if following else []
    title = "下一步决策"
    at = _iso_time((route_event or {}).get("started_at")) or _iso_time(box.get("finished_at")) or _iso_time(box.get("started_at"))
    if route_event is not None:
        at = _iso_time(route_event.get("finished_at")) or at
    goal = next_goals[0] if next_goals else ""
    text = _route_text(route, _text(box.get("name")), flows, reason, next_goals)
    return _plan_block(at=at, kind="route", title=title, text=text,
                       steps=next_goals, flows=flows, route=route,
                       reason=reason, goal=goal, next_goals=next_goals)


def _round_block_for(*, merged: list[dict[str, Any]], enrichment: Mapping[str, Any],
                     box: Mapping[str, Any], goal_fallback: str) -> dict[str, Any] | None:
    round_event = _find_merged_event(merged, "supervise.round_plan")
    if round_event is None:
        return None
    output = _mapping(round_event.get("output"))
    semantic = _mapping(output.get("semantic_output"))
    if not semantic:
        semantic = _mapping(_event_node_summary(enrichment, round_event).get("semantic_output"))
    steps = _round_plan_steps(output)
    if not steps:
        steps = _acceptance_from_semantic(semantic)
    goal = _text(_first(semantic.get("goal"), output.get("goal"), goal_fallback)).strip()[:MAX_GOAL]
    flows: list[str] = []
    current = _text(box.get("name")).strip()
    if current:
        flows.append(current)
    for item in _list(semantic.get("flows")):
        name = _text(item.get("flow") if isinstance(item, Mapping) else item).strip()
        if name and name not in flows and not _is_internal_flow("", name):
            flows.append(name)
    at = _iso_time(round_event.get("finished_at")) or _iso_time(round_event.get("started_at"))
    text = _plan_text("round", flows, goal, steps)
    return _plan_block(at=at, kind="round", title="下一轮计划", text=text, steps=steps,
                       flows=flows, goal=goal)


# ---------------------------------------------------------------------------
# Legacy fallback (no run log events): steps + cua
# ---------------------------------------------------------------------------

def _run_status_from_actions(bubble_status: str, actions: list[Mapping[str, Any]]) -> str:
    statuses = [_text(action.get("status")).strip().lower() for action in actions]
    if any(value in _FAILED_WORDS for value in statuses):
        return "failed"
    if any(value in ("pending", "pending_approval", "approved", "queued", "running") for value in statuses):
        return "running"
    if any(value in _CANCELLED_WORDS for value in statuses):
        return "cancelled"
    if statuses and all(value in _DONE_WORDS for value in statuses):
        return "done"
    return bubble_status if bubble_status in ("running", "error", "cancelled") else (bubble_status or "done")


def _cua_run_event_from_actions(actions: list[dict[str, Any]], *, bubble_status: str,
                                ts: str, event_id: str = "cua:legacy",
                                node_id: str = "computer_use") -> dict[str, Any]:
    starts = [_iso_time(action.get("created_at")) for action in actions]
    ends = [_iso_time(action.get("finished_at")) for action in actions]
    starts = [value for value in starts if value]
    ends = [value for value in ends if value]
    duration: float | None = None
    if starts and ends:
        duration = _delta_ms(min(starts, key=lambda v: _parse_iso(v) or 0.0),
                             max(ends, key=lambda v: _parse_iso(v) or 0.0))
    if duration is None:
        elapsed_values = [_float(action.get("elapsed_ms")) for action in actions]
        positive = [value for value in elapsed_values if value is not None and value > 0]
        if positive:
            duration = round(sum(positive), 1)
    error = ""
    for action in actions:
        candidate = _text(action.get("error")).strip()
        if candidate:
            error = candidate[:MAX_STRING]
            break
    status = _run_status_from_actions(bubble_status, actions)
    summary = f"{len(actions)} 条电脑操作"
    detail: dict[str, Any] = {}
    if actions:
        detail["actions"] = _clean(actions, key="actions")
    if error:
        detail["error"] = error
    return {
        "event_id": event_id,
        "event_type": "computer_use.run",
        "node_id": node_id,
        "label": "执行电脑操作",
        "status": status,
        "started_at": min(starts, key=lambda v: _parse_iso(v) or 0.0) if starts else ts,
        "finished_at": max(ends, key=lambda v: _parse_iso(v) or 0.0) if ends else "",
        "duration_ms": duration,
        "attempt": 1,
        "summary": summary,
        "error": error,
        "detail": detail,
    }


def _legacy_steps_events(steps: list[dict[str, Any]], *, bubble_status: str,
                         normalise_action: Callable[[Any], dict[str, Any] | None]) -> tuple[list[dict[str, Any]], set[str]]:
    events: list[dict[str, Any]] = []
    attached_ids: set[str] = set()
    for index, step in enumerate(steps[:MAX_LEGACY_EVENTS]):
        raw_event_type = _text(step.get("event_type")).strip()
        kind = _text(step.get("kind")).strip()
        event_type = raw_event_type or (kind if kind and kind != "step" else "legacy.step")
        step_cua = step.get("cua") if isinstance(step.get("cua"), Mapping) else None
        detail: dict[str, Any] = {}
        text_detail = _text(step.get("detail"))
        if text_detail:
            detail["text"] = text_detail[:MAX_STRING]
        if step_cua:
            normalized = normalise_action(step_cua) if callable(normalise_action) else None
            if not isinstance(normalized, Mapping):
                normalized = _normalise_action_fallback(step_cua)
            if normalized:
                action = _clean(dict(normalized), key="actions")
                detail["actions"] = [action]
                action_id = _text(action.get("action_id") or step_cua.get("id")).strip()
                if action_id:
                    attached_ids.add(action_id)
                session = _text(_first(action.get("session_id"), step_cua.get("session_id"))).strip()
                if session:
                    detail["cua_session_id"] = session
        raw_status = _text(step.get("status")).strip().lower()
        status = raw_status or (bubble_status if bubble_status in ("running", "error", "cancelled") else "done")
        error = _text(step.get("error")).strip()
        if not error and status in _FAILED_WORDS:
            error = _one_line(text_detail, MAX_SUMMARY) or "failed"
        if error:
            detail["error"] = error[:MAX_STRING]
        summary = _one_line(_first(text_detail.splitlines()[0] if text_detail else "", step.get("label")), MAX_SUMMARY)
        label = _text(step.get("label")).strip() or event_label(event_type) or event_type
        ts = _iso_time(step.get("ts")) or _text(step.get("ts")).strip()
        events.append({
            "event_id": _text(step.get("event_id")).strip() or f"step-{index + 1}",
            "event_type": event_type,
            "node_id": _text(_first(step.get("node_id"), kind)).strip(),
            "label": label,
            "status": status,
            "started_at": ts,
            "finished_at": "",
            "duration_ms": None,
            "attempt": 1,
            "summary": summary,
            "error": error[:MAX_STRING],
            "detail": detail,
        })
    return events, attached_ids


def _legacy_cua_box(cua: Mapping[str, Any], *, bubble_status: str, elapsed: float | None,
                    ts: str) -> dict[str, Any]:
    actions = [dict(item) for item in _list(cua.get("actions")) if isinstance(item, Mapping)]
    run_event = _cua_run_event_from_actions(actions, bubble_status=bubble_status, ts=ts)
    session = _text(cua.get("session_id")).strip()
    if session:
        run_event["detail"]["cua_session_id"] = session
    running = bubble_status == "running"
    duration_ms = round(elapsed * 1000.0, 1) if elapsed is not None else run_event.get("duration_ms")
    return {
        "flow_id": "computer_use",
        "name": "computer_use",
        "flow_type": "computer_use",
        "version": "",
        "label": "电脑操作",
        "status": bubble_status,
        "started_at": run_event.get("started_at") or ts,
        "finished_at": "" if running else (run_event.get("finished_at") or ts),
        "duration_ms": duration_ms,
        "planned": False,
        "event_count": 1,
        "events": [run_event],
    }


def _legacy_fallback(*, steps: list[dict[str, Any]],
                     cua: Mapping[str, Any] | None, legacy_flow_type: str,
                     bubble_status: str, elapsed: float | None, ts: str,
                     normalise_action: Callable[[Any], dict[str, Any] | None],
                     allow_steps: bool) -> list[dict[str, Any]]:
    cua_actions = [dict(item) for item in _list((cua or {}).get("actions")) if isinstance(item, Mapping)]
    cua_session = _text((cua or {}).get("session_id")).strip()
    if allow_steps and steps:
        events, attached_ids = _legacy_steps_events(steps, bubble_status=bubble_status,
                                                    normalise_action=normalise_action)
        run_actions = cua_actions
        if attached_ids:
            run_actions = [action for action in cua_actions
                           if _text(action.get("action_id")).strip() not in attached_ids]
        if run_actions:
            run_event = _cua_run_event_from_actions(run_actions, bubble_status=bubble_status, ts=ts)
            if cua_session:
                run_event["detail"]["cua_session_id"] = cua_session
            events.append(run_event)
        if not events:
            return []
        first = events[0]
        last = events[-1]
        running = bubble_status == "running"
        flow_type = legacy_flow_type or "legacy"
        duration_ms = round(elapsed * 1000.0, 1) if elapsed is not None else None
        box = {
            "flow_id": "legacy",
            "name": flow_type,
            "flow_type": flow_type,
            "version": "",
            "label": "历史记录",
            "status": bubble_status,
            "started_at": _text(first.get("started_at")) or ts,
            "finished_at": "" if running else (_text(last.get("finished_at")) or _text(last.get("started_at")) or ts),
            "duration_ms": duration_ms,
            "planned": False,
            "event_count": len(events),
            "events": events,
        }
        return [box]
    if cua_actions:
        return [_legacy_cua_box(cua, bubble_status=bubble_status, elapsed=elapsed, ts=ts)]
    return []


# ---------------------------------------------------------------------------
# Flow-file-only fallback + planned-only flow boxes
# ---------------------------------------------------------------------------

def _flow_file_boxes(enrichments: Mapping[str, Mapping[str, Any]], *, order: list[str],
                     job_status: str,
                     normalise_action: Callable[[Any], dict[str, Any] | None]) -> list[dict[str, Any]]:
    boxes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fid in list(order) + [key for key in enrichments if key not in order]:
        if fid in seen or fid not in enrichments:
            continue
        seen.add(fid)
        enrichment = enrichments[fid]
        ftype = _text(enrichment.get("flow_type")).strip()
        if _is_internal_flow(fid, ftype):
            continue
        summaries = _mapping(enrichment.get("node_summaries"))
        outputs = _mapping(enrichment.get("node_outputs"))
        order_nodes: list[str] = []
        for key in ("completed_node_ids", "failed_node_ids", "skipped_node_ids", "ready_node_ids"):
            for node_id in _list(enrichment.get(key)):
                name = _text(node_id).strip()
                if name and name not in order_nodes:
                    order_nodes.append(name)
        remaining = sorted(
            [key for key in summaries if key not in order_nodes],
            key=lambda key: (_parse_iso(summaries[key].get("started_at")) or 0.0) if isinstance(summaries[key], Mapping) else 0.0,
        )
        order_nodes.extend(remaining)
        events: list[dict[str, Any]] = []
        for node_id in order_nodes[:MAX_FLOW_EVENTS]:
            ns = summaries.get(node_id)
            if not isinstance(ns, Mapping):
                continue
            node_out = _mapping(outputs.get(node_id))
            merged = {
                "event_id": _text(_first(ns.get("event_id"), enrichment.get("node_event_ids", {}).get(node_id))).strip(),
                "event_type": _text(_first(ns.get("event_type"), node_id)).strip(),
                "node_id": node_id,
                "status": _text(ns.get("status")).strip().lower(),
                "phase": "finished",
                "started_at": _iso_time(ns.get("started_at")),
                "finished_at": _iso_time(ns.get("finished_at")),
                "duration_ms": _float(ns.get("duration_ms")),
                "attempt": _int(_first(ns.get("attempt"), 1), 1) or 1,
                "output": node_out,
                "error": _text(ns.get("error")),
                "first_index": len(events),
            }
            events.append(_extract_event(merged, node_summary=ns, node_output=node_out,
                                         cua=None, normalise_action=normalise_action))
        status = _flow_status(enrichment, [
            {"status": _text(row.get("status")).strip().lower()}
            for row in summaries.values() if isinstance(row, Mapping)
        ], None, job_status)
        started = _iso_time(enrichment.get("started_at"))
        finished = _iso_time(enrichment.get("finished_at"))
        duration = _float(enrichment.get("duration_ms"))
        if not started:
            starts = [_iso_time(row.get("started_at")) for row in summaries.values()
                      if isinstance(row, Mapping) and row.get("started_at")]
            starts = [value for value in starts if value]
            started = min(starts, key=lambda v: _parse_iso(v) or 0.0) if starts else _iso_time(enrichment.get("created_at"))
        if not finished:
            ends = [_iso_time(row.get("finished_at")) for row in summaries.values()
                    if isinstance(row, Mapping) and row.get("finished_at")]
            ends = [value for value in ends if value]
            if ends and status not in _RUNNING_WORDS:
                finished = max(ends, key=lambda v: _parse_iso(v) or 0.0)
            elif status not in _RUNNING_WORDS and enrichment.get("updated_at"):
                finished = _iso_time(enrichment.get("updated_at"))
        if duration is None and started and finished:
            duration = _delta_ms(started, finished)
        name = ftype or fid or "flow"
        boxes.append({
            "flow_id": fid,
            "name": name,
            "flow_type": ftype or name,
            "version": _text(enrichment.get("definition_version")).strip(),
            "label": flow_label(ftype or name, name),
            "status": status,
            "started_at": started,
            "finished_at": finished,
            "duration_ms": duration,
            "planned": bool(_text(enrichment.get("definition_version")).strip()),
            "event_count": len(events),
            "events": events,
        })
    return boxes


def _planned_only_boxes(plan_rows: list[dict[str, Any]], *, job_status: str,
                        fallback_at: str) -> list[dict[str, Any]]:
    boxes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for plan in plan_rows:
        fid = _text(plan.get("flow_id")).strip()
        name = _text(plan.get("name")).strip()
        key = fid or name
        if not key or key in seen:
            continue
        seen.add(key)
        version = _text(plan.get("version")).strip()
        status = _norm_flow_status(job_status) or "running"
        boxes.append({
            "flow_id": fid,
            "name": name or fid or "flow",
            "flow_type": name or fid or "flow",
            "version": version,
            "label": flow_label(name or fid, name),
            "status": status,
            "started_at": _iso_time(plan.get("at")) or fallback_at,
            "finished_at": "",
            "duration_ms": None,
            "planned": True,
            "event_count": 0,
            "events": [],
        })
    return boxes


# ---------------------------------------------------------------------------
# CUA enrichment of run-log boxes
# ---------------------------------------------------------------------------

def _attach_cua_to_boxes(boxes: list[dict[str, Any]], *, cua: Mapping[str, Any] | None,
                         bubble_status: str, elapsed: float | None, ts: str,
                         normalise_action: Callable[[Any], dict[str, Any] | None]) -> list[dict[str, Any]]:
    if not cua:
        return boxes
    legacy_actions = [dict(item) for item in _list(cua.get("actions")) if isinstance(item, Mapping)]
    if not legacy_actions:
        return boxes
    session = _text(cua.get("session_id")).strip()
    target = None
    for box in boxes:
        if _text(box.get("flow_type")).strip() == "computer_use" or any(
                _text(event.get("event_type")).strip() == "computer_use.run"
                for event in box.get("events") or []):
            target = box
            break
    if target is None:
        boxes.append(_legacy_cua_box(cua, bubble_status=bubble_status, elapsed=elapsed, ts=ts))
        return boxes
    run_events = [event for event in target.get("events") or []
                  if _text(event.get("event_type")).strip() == "computer_use.run"]
    if not run_events:
        run_event = _cua_run_event_from_actions(legacy_actions, bubble_status=bubble_status, ts=ts)
        if session:
            run_event["detail"]["cua_session_id"] = session
        target["events"].append(run_event)
        target["event_count"] = len(target["events"])
        return boxes
    for event in run_events:
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        if not detail.get("actions"):
            actions = []
            for item in legacy_actions[:MAX_ACTIONS]:
                normalised = normalise_action(item) if callable(normalise_action) else None
                if not isinstance(normalised, Mapping):
                    normalised = _normalise_action_fallback(item)
                if normalised:
                    actions.append(_clean(dict(normalised), key="actions"))
            if actions:
                detail["actions"] = actions
        if session and not detail.get("cua_session_id"):
            detail["cua_session_id"] = session[:200]
        event["detail"] = detail
    return boxes


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def build_bubble_trace(*, record: Mapping[str, Any] | None = None,
                       extra: Mapping[str, Any] | None = None,
                       job: Mapping[str, Any] | None = None,
                       job_id: Any = "",
                       workspace: str | Path | None = None,
                       flow_state: Mapping[str, Any] | None = None,
                       inline_run_log: Iterable[Mapping[str, Any]] | None = None,
                       cua: Mapping[str, Any] | None = None,
                       steps: list[dict[str, Any]] | None = None,
                       steps_source: str = "none",
                       legacy_flow_type: str = "",
                       bubble_status: str = "done",
                       raw_status: str = "",
                       elapsed: float | None = None,
                       ts: str = "",
                       normalise_action: Callable[[Any], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """Build ``trace_version/plan/flows/trace/internal_flows`` for one bubble."""
    job_map = dict(job) if isinstance(job, Mapping) else {}
    steps = list(steps or [])
    cua_map = dict(cua) if isinstance(cua, Mapping) and cua else None
    action_normaliser: Callable[[Any], dict[str, Any] | None] = (
        normalise_action if callable(normalise_action) else _normalise_action_fallback)

    data = load_run_log_data(workspace, job_id)
    if not data.get("has_rows") and inline_run_log:
        inline_rows = [row for row in inline_run_log if isinstance(row, Mapping)]
        if inline_rows:
            data = compact_run_log_rows(inline_rows)

    run_intake = data.get("run_intake")
    flow_plans = list(data.get("flow_plans") or [])
    job_terminals = list(data.get("job_terminals") or [])
    job_status = _text(_first(job_map.get("status"), raw_status)).strip().lower()

    # ---- flow enrichments -------------------------------------------------
    enrichments: dict[str, dict[str, Any]] = {}
    primary_enrichment: dict[str, Any] | None = None
    if isinstance(flow_state, Mapping) and flow_state:
        primary_enrichment = load_flow_enrichment(workspace, None, raw=flow_state)
        pfid = _text(primary_enrichment.get("flow_id")).strip() or _text(job_map.get("flow_id")).strip()
        if pfid:
            enrichments[pfid] = primary_enrichment

    groups = _group_events(data.get("events") or [], job_map)
    needed_ids: list[str] = []
    for group in groups.values():
        fid = _text(group.get("flow_id")).strip()
        if fid and fid not in needed_ids:
            needed_ids.append(fid)
    for plan in flow_plans:
        fid = _text(plan.get("flow_id")).strip()
        if fid and fid not in needed_ids:
            needed_ids.append(fid)
    job_flow_id = _text(job_map.get("flow_id")).strip()
    if job_flow_id and job_flow_id not in needed_ids:
        needed_ids.append(job_flow_id)
    for fid in needed_ids:
        if fid and fid not in enrichments:
            loaded = load_flow_enrichment(workspace, fid)
            if loaded:
                enrichments[fid] = loaded
    if not data.get("events") and not flow_plans:
        for fid, loaded in discover_flow_enrichments(workspace, job_id).items():
            enrichments.setdefault(fid, loaded)
        if primary_enrichment and primary_enrichment.get("flow_id"):
            enrichments.setdefault(primary_enrichment["flow_id"], primary_enrichment)

    # ---- group classification / ordering ----------------------------------
    planned_rows_all = flow_plans
    visible_plan_rows = [
        plan for plan in planned_rows_all
        if not _is_internal_flow(_text(plan.get("flow_id")), _text(plan.get("name")))
    ]
    planned_by_id: dict[str, dict[str, Any]] = {}
    planned_names: list[str] = []
    for plan in visible_plan_rows:
        fid = _text(plan.get("flow_id")).strip()
        name = _text(plan.get("name")).strip()
        if fid:
            planned_by_id.setdefault(fid, plan)
        if name and name not in planned_names:
            planned_names.append(name)

    # A run_intake carries the initially planned flow_plan; only trust it when
    # no separate flow_plan row exists and it matches the visible event flow (a
    # pre-created flow may have been switched, e.g. project_iteration -> direct_answer).
    intake_plan = _mapping((run_intake or {}).get("flow_plan"))
    intake_name = _text(intake_plan.get("name")).strip()
    intake_flow_id = _text((run_intake or {}).get("flow_id")).strip()
    if not visible_plan_rows and intake_name and not _is_internal_flow(intake_flow_id, intake_name):
        visible_types = {_text(group.get("flow_type")).strip() for group in groups.values()}
        visible_ids = {_text(group.get("flow_id")).strip() for group in groups.values()}
        matched = bool(
            (intake_flow_id and intake_flow_id in visible_ids)
            or (not groups and not data.get("events"))
            or (intake_name in visible_types)
        )
        if matched:
            if intake_name not in planned_names:
                planned_names.append(intake_name)
            intake_row = {
                "at": _iso_time((run_intake or {}).get("at")),
                "flow_id": intake_flow_id,
                "name": intake_name,
                "version": _text(intake_plan.get("version")).strip(),
                "reason": "run_intake",
            }
            if intake_flow_id:
                planned_by_id.setdefault(intake_flow_id, intake_row)
            visible_plan_rows.append(intake_row)

    order_map: dict[str, int] = {}
    next_order = 0
    for plan in flow_plans:
        fid = _text(plan.get("flow_id")).strip()
        key = fid or _text(plan.get("name")).strip()
        if key and key not in order_map:
            order_map[key] = next_order
            next_order += 1
    for group in groups.values():
        fid = _text(group.get("flow_id")).strip()
        key = fid or (f"type:{group.get('flow_type')}" if group.get("flow_type") else "__default__")
        if key not in order_map:
            order_map[key] = next_order
            next_order += 1
        group["order"] = order_map.get(key, next_order)

    internal_groups: list[dict[str, Any]] = []
    visible_groups: list[dict[str, Any]] = []
    for group in groups.values():
        if _is_internal_flow(group.get("flow_id", ""), group.get("flow_type", ""), group.get("rows")):
            internal_groups.append(group)
        else:
            visible_groups.append(group)
    internal_groups.sort(key=lambda g: g.get("order", 0))
    visible_groups.sort(key=lambda g: g.get("order", 0))

    def terminal_for(fid: str) -> dict[str, Any] | None:
        for terminal in reversed(job_terminals):
            if _text(terminal.get("flow_id")).strip() == fid:
                return terminal
        return None

    # ---- internal flow boxes (never rendered, kept for debugging) ---------
    internal_flows: list[dict[str, Any]] = []
    for group in internal_groups[:MAX_FLOWS]:
        fid = _text(group.get("flow_id")).strip()
        ftype = _text(group.get("flow_type")).strip()
        enrichment = enrichments.get(fid) or {}
        merged = _merge_event_rows(group.get("rows") or [])
        plan_row = None
        name, real_type = _box_name(fid, ftype, plan_row, enrichment)
        if not real_type or "lifecycle_notification" not in real_type:
            real_type = "lifecycle_notification"
            name = "lifecycle_notification"
        box, _ = _build_flow_box(
            flow_id=fid, flow_type=real_type, name=name, enrichment=enrichment,
            plan_row=plan_row, merged=merged, terminal=terminal_for(fid),
            job_status=job_status, planned=False, cua=None,
            normalise_action=action_normaliser, internal=True,
        )
        internal_flows.append(box)

    # ---- visible flow boxes from run log events ---------------------------
    visible_records: list[dict[str, Any]] = []
    for group in visible_groups[:MAX_FLOWS]:
        fid = _text(group.get("flow_id")).strip()
        ftype = _text(group.get("flow_type")).strip()
        enrichment = enrichments.get(fid) or {}
        if not enrichment and primary_enrichment:
            # flow_state passed without a matching id and there is one visible flow
            if len(visible_groups) == 1:
                enrichment = primary_enrichment
                pfid = _text(primary_enrichment.get("flow_id")).strip()
                if pfid and not fid:
                    fid = pfid
        plan_row = planned_by_id.get(fid)
        name, real_type = _box_name(fid, ftype, plan_row, enrichment)
        merged = _merge_event_rows(group.get("rows") or [])
        planned = bool(
            (fid and fid in planned_by_id)
            or (name and name in planned_names)
            or _text(enrichment.get("definition_version")).strip()
        )
        box, _ = _build_flow_box(
            flow_id=fid, flow_type=real_type, name=name, enrichment=enrichment,
            plan_row=plan_row, merged=merged, terminal=terminal_for(fid),
            job_status=job_status, planned=planned, cua=cua_map,
            normalise_action=action_normaliser,
        )
        visible_records.append({
            "group": group,
            "box": box,
            "enrichment": enrichment,
            "merged": merged,
            "name": name,
        })

    visible_boxes = [record["box"] for record in visible_records]

    # ---- fallback selection ----------------------------------------------
    run_log_mode = False       # true when visible boxes came from run log/plan
    legacy_mode = False
    if visible_records:
        run_log_mode = True
        plan_goal = _intent_goal({}, run_intake, job_map)
        if not planned_names:
            for record in visible_records:
                name = _text(record["name"]).strip()
                if name and name not in planned_names:
                    planned_names.append(name)
        if not plan_goal:
            for record in visible_records:
                for item in record["merged"]:
                    if _text(item.get("event_type")) == "supervise.round_plan":
                        semantic = _mapping(_mapping(item.get("output")).get("semantic_output"))
                        plan_goal = _text(semantic.get("goal")).strip()
                        if not plan_goal:
                            for flow_item in _list(semantic.get("flows")):
                                if isinstance(flow_item, Mapping):
                                    plan_goal = _text(flow_item.get("goal")).strip()
                                    if plan_goal:
                                        break
                        break
                if plan_goal:
                    break
        if not plan_goal:
            plan_goal = _fallback_goal(run_intake, job_map)
        entry_flows = list(planned_names)
        if not entry_flows:
            entry_flows = [record["name"] for record in visible_records if _text(record["name"]).strip()]
        entry_at = ""
        if visible_plan_rows:
            entry_at = _iso_time(visible_plan_rows[0].get("at"))
        if not entry_at:
            entry_at = _iso_time((run_intake or {}).get("at"))
        if not entry_at:
            entry_at = _iso_time(visible_records[0]["box"].get("started_at")) or ts
        entry_steps: list[str] = []
        for record in visible_records:
            round_event = _find_merged_event(record["merged"], "supervise.round_plan")
            if round_event is not None:
                entry_steps = _round_plan_steps(_mapping(round_event.get("output")))
                if not entry_steps:
                    entry_steps = _round_plan_steps(
                        {"semantic_output": _event_node_summary(record["enrichment"], round_event).get("semantic_output") or {}})
                if entry_steps:
                    break
        if not entry_steps:
            for record in visible_records:
                plan_event = _find_merged_event(record["merged"], "project.plan_propose")
                if plan_event is not None:
                    ns_semantic = _mapping(_event_node_summary(record["enrichment"], plan_event)
                                           .get("semantic_output"))
                    entry_steps = _plan_propose_steps(_mapping(plan_event.get("output")), ns_semantic)
                    if entry_steps:
                        break
        if not entry_steps:
            precomputed = _precomputed_steps({}, run_intake, job_map)
            if precomputed and (_is_iteration_like(entry_flows) or len(precomputed) > 1):
                entry_steps = precomputed
        entry_steps = entry_steps[:MAX_PLAN_STEPS]
        entry_block = _plan_block(
            at=entry_at, kind="entry", title="本轮计划",
            text=_plan_text("entry", entry_flows, plan_goal, entry_steps),
            steps=entry_steps, flows=entry_flows, goal=plan_goal,
        )

        route_blocks: list[dict[str, Any] | None] = []
        round_blocks: list[dict[str, Any] | None] = [None] * len(visible_records)
        for index, record in enumerate(visible_records):
            next_name = ""
            if index + 1 < len(visible_records):
                next_name = _text(visible_records[index + 1]["name"]).strip()
            route_blocks.append(_route_block_for(
                merged=record["merged"], enrichment=record["enrichment"],
                box=record["box"], next_name=next_name,
            ))
            if index > 0:
                round_blocks[index] = _round_block_for(
                    merged=record["merged"], enrichment=record["enrichment"],
                    box=record["box"], goal_fallback=plan_goal,
                )

        # Attach legacy CUA actions that never made it into a run-log event.
        visible_boxes = _attach_cua_to_boxes(
            visible_boxes, cua=cua_map, bubble_status=bubble_status,
            elapsed=elapsed, ts=ts, normalise_action=action_normaliser,
        )
        box_by_name = {id(record["box"]): record["box"] for record in visible_records}
        trace: list[dict[str, Any]] = [{"type": "plan", "plan": entry_block}]
        for index, record in enumerate(visible_records):
            if index > 0:
                if route_blocks[index - 1] is not None:
                    trace.append({"type": "plan", "plan": route_blocks[index - 1]})
                if round_blocks[index] is not None:
                    trace.append({"type": "plan", "plan": round_blocks[index]})
            box = box_by_name.get(id(record["box"]), record["box"])
            trace.append({"type": "flow", "flow": box})
        if visible_records and route_blocks[-1] is not None:
            trace.append({"type": "plan", "plan": route_blocks[-1]})
        # Any CUA-only box appended after the run-log flows.
        for box in visible_boxes:
            if box not in [record["box"] for record in visible_records]:
                trace.append({"type": "flow", "flow": box})
        plan_blocks = [item["plan"] for item in trace if item.get("type") == "plan"]
        return {
            "trace_version": TRACE_VERSION,
            "plan": plan_blocks,
            "flows": visible_boxes,
            "trace": trace,
            "internal_flows": internal_flows,
        }

    # No visible run-log flow events: legacy steps/cua, then flow files, then
    # queued planned-only flows.
    allow_steps = steps_source == "explicit" or (steps_source == "flow" and not enrichments)
    legacy_boxes = _legacy_fallback(
        steps=steps, cua=cua_map,
        legacy_flow_type=legacy_flow_type, bubble_status=bubble_status,
        elapsed=elapsed, ts=ts, normalise_action=action_normaliser,
        allow_steps=allow_steps,
    )
    if legacy_boxes:
        trace = [{"type": "flow", "flow": box} for box in legacy_boxes]
        return {
            "trace_version": TRACE_VERSION,
            "plan": [],
            "flows": legacy_boxes,
            "trace": trace,
            "internal_flows": internal_flows,
        }

    flow_order = needed_ids + [fid for fid in enrichments if fid not in needed_ids]
    # Flow files are only a substitute for a missing run log; when the run log
    # exists (even with only lifecycle_notification rows) it is authoritative.
    file_boxes = [] if data.get("has_rows") else _flow_file_boxes(
        enrichments, order=flow_order, job_status=job_status,
        normalise_action=action_normaliser)
    if file_boxes:
        trace = [{"type": "flow", "flow": box} for box in file_boxes]
        return {
            "trace_version": TRACE_VERSION,
            "plan": [],
            "flows": file_boxes,
            "trace": trace,
            "internal_flows": internal_flows,
        }

    terminal_bubble = bubble_status in ("done", "error", "cancelled")
    terminal_job = job_status in ("done", "completed", "failed", "error", "cancelled", "canceled")
    # A terminal job whose only recorded events are internal lifecycle rows did
    # not run its pre-created flow (e.g. suppressed output): render nothing.
    if visible_plan_rows and not (internal_flows and (terminal_bubble or terminal_job)):
        planned_boxes = _planned_only_boxes(
            visible_plan_rows,
            job_status=job_status or ("completed" if bubble_status == "done" else bubble_status),
            fallback_at=_iso_time((run_intake or {}).get("at")) or ts,
        )
        if planned_boxes:
            entry_flows = list(planned_names) or [box["name"] for box in planned_boxes]
            goal = _intent_goal({}, run_intake, job_map) or _fallback_goal(run_intake, job_map)
            precomputed = _precomputed_steps({}, run_intake, job_map)
            steps = precomputed if (_is_iteration_like(entry_flows) or len(precomputed) > 1) else []
            steps = steps[:MAX_PLAN_STEPS]
            entry_at = _iso_time(visible_plan_rows[0].get("at")) or _iso_time((run_intake or {}).get("at")) or ts
            entry_block = _plan_block(
                at=entry_at, kind="entry", title="本轮计划",
                text=_plan_text("entry", entry_flows, goal, steps),
                steps=steps, flows=entry_flows, goal=goal,
            )
            trace = [{"type": "plan", "plan": entry_block}]
            for box in planned_boxes:
                trace.append({"type": "flow", "flow": box})
            return {
                "trace_version": TRACE_VERSION,
                "plan": [entry_block],
                "flows": planned_boxes,
                "trace": trace,
                "internal_flows": internal_flows,
            }

    return {
        "trace_version": TRACE_VERSION,
        "plan": [],
        "flows": [],
        "trace": [],
        "internal_flows": internal_flows,
    }


__all__ = [
    "TRACE_VERSION", "EVENT_LABELS", "FLOW_LABELS", "event_label", "flow_label",
    "build_bubble_trace", "compact_run_log_rows", "compact_flow",
    "load_run_log_data", "load_flow_enrichment", "discover_flow_enrichments",
]
