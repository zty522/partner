"""Deterministic usage signal extraction (G12).

Foreground work never calls a model here: rules extract correction / repetition /
failure / abandonment / follow-up / latency signals from conversation + job
records.  A *controlled* LLM extractor may be injected by a background job; its
output is schema-filtered and redacted before it becomes a signal.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, Iterable, List, Optional

SIGNAL_TYPES = ("correction", "repeat_question", "job_failed", "abandoned_turn",
                "follow_up", "latency_complaint", "slow_job")
_ALLOWED = frozenset(SIGNAL_TYPES)
SEVERITY = {"correction": 4, "repeat_question": 3, "job_failed": 5,
            "abandoned_turn": 3, "follow_up": 2, "latency_complaint": 3,
            "slow_job": 2}

_CORRECTION_RE = re.compile(r"(不对|不是|应该是|别这样|错了|重新|再试|不满意|你搞错|纠正)")
_FOLLOWUP_RE = re.compile(r"^\s*(再|继续|接着|然后|补充|还有|另外|这个|那个|上面|刚才|刚才那个)")
_DELAY_RE = re.compile(r"(太慢|很久|超时|卡住|等了|这么慢|耗时)")
_PATH_RE = re.compile("(?:" + "/export/" + "home/" + r"|/home/)[^\s\"'，。；、]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TOKEN_RE = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._~+/=-]{6,})")


def redact(text: Any, *, max_chars: int = 300) -> str:
    value = str(text or "")
    value = _PATH_RE.sub("[path]", value)
    value = _EMAIL_RE.sub("[email]", value)
    value = _TOKEN_RE.sub("[redacted]", value)
    return value[: max(0, int(max_chars))]


def _signal_id(kind: str, source_id: str, index: int) -> str:
    digest = hashlib.sha256(f"{kind}|{source_id}|{index}".encode("utf-8")).hexdigest()
    return f"sig_{digest[:16]}"


def _norm(text: Any) -> str:
    return re.sub(r"[\s，。！？；：,.!?;:]+", "", str(text or "")).lower()


def _similar(left: str, right: str) -> bool:
    a, b = _norm(left), _norm(right)
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) >= 8 and (a in b or b in a)


def _row(kind: str, evidence: Any, *, conversation_id: str = "", job_id: str = "",
         index: int = 0, source: str = "rule", severity: Optional[int] = None) -> Dict[str, Any]:
    source_id = conversation_id or job_id or "unknown"
    return {"id": _signal_id(kind, source_id, index), "type": kind,
            "severity": int(severity or SEVERITY.get(kind, 2)),
            "conversation_id": conversation_id, "job_id": job_id,
            "evidence": redact(evidence), "source": source}


def extract_signals(conversations: Iterable[Dict[str, Any]],
                    jobs: Iterable[Dict[str, Any]], *,
                    llm_extractor: Optional[Callable[[Dict[str, Any]], Any]] = None,
                    max_rows: int = 500) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for conversation in conversations or []:
        if not isinstance(conversation, dict):
            continue
        conversation_id = str(conversation.get("conversation_id") or "")
        messages = [message for message in conversation.get("messages") or []
                    if isinstance(message, dict)]
        users = [message for message in messages if message.get("role") == "user"]
        for index, message in enumerate(users):
            text = str(message.get("text") or "")
            if _CORRECTION_RE.search(text):
                rows.append(_row("correction", text, conversation_id=conversation_id, index=index))
            if index > 0 and _similar(text, users[index - 1].get("text")):
                rows.append(_row("repeat_question", text, conversation_id=conversation_id,
                                 index=index))
            elif index > 0 and _FOLLOWUP_RE.search(text):
                rows.append(_row("follow_up", text, conversation_id=conversation_id, index=index))
            if _DELAY_RE.search(text):
                rows.append(_row("latency_complaint", text, conversation_id=conversation_id,
                                 index=index))
        if messages and str(messages[-1].get("role") or "") == "user" and len(messages) > 1:
            rows.append(_row("abandoned_turn", messages[-1].get("text"),
                             conversation_id=conversation_id, index=len(messages)))
        if llm_extractor is not None:
            try:
                extra = llm_extractor(conversation) or []
            except Exception:  # noqa: BLE001 - controlled extraction must not break rules
                extra = []
            for index, item in enumerate(extra if isinstance(extra, list) else []):
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("type") or "")
                evidence = item.get("evidence")
                if kind in _ALLOWED and evidence:
                    rows.append(_row(kind, evidence, conversation_id=conversation_id,
                                     index=1000 + index, source="llm",
                                     severity=item.get("severity")))
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        job_id = str(job.get("job_id") or "")
        status = str(job.get("status") or "")
        if status in {"failed", "blocked", "cancelled"}:
            rows.append(_row("job_failed", job.get("error") or status, job_id=job_id))
        elapsed = job.get("elapsed_seconds") or job.get("duration_seconds")
        try:
            elapsed_value = float(elapsed or 0)
        except (TypeError, ValueError):
            elapsed_value = 0.0
        if elapsed_value > 600:
            rows.append(_row("slow_job", f"{int(elapsed_value)}s", job_id=job_id))
    return rows[: max(1, int(max_rows))]


def summarize(signals: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    rows = [row for row in signals or [] if isinstance(row, dict)]
    counts: Dict[str, int] = {}
    for row in rows:
        counts[str(row.get("type"))] = counts.get(str(row.get("type")), 0) + 1
    return {"total": len(rows), "by_type": dict(sorted(counts.items())),
            "severity_sum": sum(int(row.get("severity") or 0) for row in rows)}


__all__ = ["SEVERITY", "SIGNAL_TYPES", "extract_signals", "redact", "summarize"]
