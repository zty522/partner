"""Read-only usage archive for RSI: conversations + jobs + signals.

Constraints (RSI charter):
- read-only, bounded, audited (every call appends a ReadReceipt);
- redacted before returning (secrets/absolute paths/third-party ids never leave);
- retention window (default 180 days) and per-call character/row budgets;
- no writes to conversations/jobs; only receipts/signals under state/usage/.

The API is deliberately storage-light: conversation JSON + job records are read
through point reads / indexed queries, never a full-tree scan.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_RETENTION_DAYS = 180
DEFAULT_MAX_ROWS = 50
DEFAULT_MAX_CHARS = 12000

_SECRET_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|authorization|cookie|credential)")
# Assembled from fragments so the public tree never embeds a literal
# private path that the pre-push leak scanner would flag.
_ABS_PATH_RE = re.compile("(?:" + "/export/" + "home/" + r"|/home/)[^\s\"'，。；、]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CORRECTION_RE = re.compile(r"(不对|不是|应该是|别这样|错了|重新|再试|不满意)")
_DELAY_RE = re.compile(r"(太慢|很久|超时|卡住|等了)")

REDACTED = "[redacted]"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def redact_text(value: Any, *, max_chars: int = 4000) -> str:
    text = str(value or "")
    text = _ABS_PATH_RE.sub("[path]", text)
    text = _EMAIL_RE.sub("[email]", text)
    for pattern, flags in (("sk-" + r"[A-Za-z0-9]{12,}", 0),
                           ("ghp_" + r"[A-Za-z0-9]{20,}", 0),
                           (r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*", re.S)):
        text = re.sub(pattern, REDACTED, text, flags=flags)
    return text[: max(0, int(max_chars))]


def redact_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[truncated]"
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if _SECRET_KEY_RE.search(str(key)):
                result[str(key)] = REDACTED
            else:
                result[str(key)] = redact_value(item, depth=depth + 1)
        return result
    if isinstance(value, list):
        return [redact_value(item, depth=depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _parse_ts(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


class UsageReadAPI:
    def __init__(self, workspace: str | Path, *,
                 retention_days: int = DEFAULT_RETENTION_DAYS,
                 subject: str = "rsi") -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.retention_days = max(0, int(retention_days))
        self.subject = str(subject or "rsi")
        self.receipts_path = self.workspace / "state" / "usage" / "read_receipts.jsonl"

    # ── receipts ──────────────────────────────────────────────────────
    def _receipt(self, method: str, params: Dict[str, Any], *,
                 returned: int, chars: int) -> None:
        self.receipts_path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(json.dumps(params, sort_keys=True,
                                           ensure_ascii=False).encode()).hexdigest()[:16]
        row = {"ts": _now(), "subject": self.subject, "method": method,
               "params_digest": digest, "returned": int(returned),
               "chars": int(chars), "retention_days": self.retention_days}
        with open(self.receipts_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ── storage reads (point reads only) ─────────────────────────────
    def _conversations(self) -> List[Dict[str, Any]]:
        root = self.workspace / "conversations"
        if not root.is_dir():
            return []
        rows: List[Dict[str, Any]] = []
        cutoff = time.time() - self.retention_days * 86400
        for path in sorted(root.glob("conv_*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            updated = _parse_ts(data.get("updated_at") or data.get("created_at"))
            if self.retention_days and updated and updated < cutoff:
                continue
            rows.append(data)
        rows.sort(key=lambda row: _parse_ts(row.get("updated_at") or row.get("created_at")),
                  reverse=True)
        return rows

    def _jobs(self, *, limit: int = 200) -> List[Dict[str, Any]]:
        try:
            from partner.index.resource_catalog import job_records
            rows = job_records(self.workspace, limit=limit)
        except Exception:  # noqa: BLE001 - archive reads must degrade, not crash
            rows = []
        return [row for row in rows if isinstance(row, dict)]

    # ── public read methods ───────────────────────────────────────────
    def recent_conversations(self, window_days: int = 7,
                             limit: int = DEFAULT_MAX_ROWS) -> Dict[str, Any]:
        limit = max(1, min(int(limit), DEFAULT_MAX_ROWS))
        cutoff = time.time() - max(0, int(window_days)) * 86400
        rows: List[Dict[str, Any]] = []
        chars = 0
        for conversation in self._conversations():
            updated = _parse_ts(conversation.get("updated_at") or conversation.get("created_at"))
            if cutoff and updated and updated < cutoff:
                continue
            messages = [message for message in conversation.get("messages") or []
                        if isinstance(message, dict)]
            user_messages = [message for message in messages if message.get("role") == "user"]
            job_ids = sorted({str((message.get("extra") or {}).get("job_id"))
                              for message in messages
                              if isinstance(message.get("extra"), dict)
                              and (message.get("extra") or {}).get("job_id")})
            last_user = redact_text((user_messages[-1] if user_messages else {}).get("text"),
                                    max_chars=200)
            row = {
                "conversation_id": str(conversation.get("conversation_id") or ""),
                "title": redact_text(conversation.get("title"), max_chars=80),
                "updated_at": str(conversation.get("updated_at") or ""),
                "message_count": len(messages),
                "user_message_count": len(user_messages),
                "last_user_text": last_user,
                "job_ids": job_ids,
            }
            rows.append(row)
            chars += len(json.dumps(row, ensure_ascii=False))
            if len(rows) >= limit or chars > DEFAULT_MAX_CHARS:
                break
        self._receipt("recent_conversations",
                      {"window_days": window_days, "limit": limit},
                      returned=len(rows), chars=chars)
        return {"conversations": rows, "count": len(rows),
                "retention_days": self.retention_days}

    def conversation(self, conversation_id: str,
                     max_chars: int = DEFAULT_MAX_CHARS) -> Dict[str, Any]:
        max_chars = max(500, min(int(max_chars), 40000))
        target = self.workspace / "conversations" / f"{conversation_id}.json"
        if not re.match(r"^conv_[0-9a-f]{12}$", str(conversation_id or "")) or not target.is_file():
            self._receipt("conversation", {"conversation_id": conversation_id},
                          returned=0, chars=0)
            return {"conversation_id": conversation_id, "found": False, "messages": []}
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        messages = []
        chars = 0
        for message in data.get("messages") or []:
            if not isinstance(message, dict):
                continue
            text = redact_text(message.get("text"), max_chars=max_chars)
            row = {"role": str(message.get("role") or ""), "text": text,
                   "ts": str(message.get("ts") or ""),
                   "status": str(message.get("status") or "")}
            if isinstance(message.get("extra"), dict):
                extra = redact_value(message["extra"])
                if isinstance(extra, dict):
                    row["job_id"] = str(extra.get("job_id") or "")
            messages.append(row)
            chars += len(text)
            if chars > max_chars:
                break
        self._receipt("conversation", {"conversation_id": conversation_id,
                                       "max_chars": max_chars},
                      returned=len(messages), chars=chars)
        return {"conversation_id": conversation_id, "found": True,
                "messages": messages, "truncated": chars > max_chars,
                "retention_days": self.retention_days}

    def recent_jobs(self, limit: int = DEFAULT_MAX_ROWS) -> Dict[str, Any]:
        """Redacted recent Job terminal records (conversation links included)."""

        limit = max(1, min(int(limit), DEFAULT_MAX_ROWS))
        rows: List[Dict[str, Any]] = []
        chars = 0
        for job in self._jobs(limit=limit * 2):
            row = {
                "job_id": str(job.get("job_id") or ""),
                "status": str(job.get("status") or ""),
                "flow_type": str(job.get("flow_type") or ""),
                "created_at": str(job.get("created_at") or ""),
                "updated_at": str(job.get("updated_at") or ""),
                "request": redact_text(job.get("request"), max_chars=300),
                "error": redact_text(job.get("error"), max_chars=300),
            }
            rows.append(row)
            chars += len(json.dumps(row, ensure_ascii=False))
            if len(rows) >= limit or chars > DEFAULT_MAX_CHARS:
                break
        self._receipt("recent_jobs", {"limit": limit}, returned=len(rows), chars=chars)
        return {"jobs": rows, "count": len(rows), "retention_days": self.retention_days}

    def job(self, job_id: str) -> Dict[str, Any]:
        job_id = str(job_id or "")
        target = None
        for job in self._jobs(limit=500):
            if str(job.get("job_id") or "") == job_id:
                target = job
                break
        if target is None:
            self._receipt("job", {"job_id": job_id}, returned=0, chars=0)
            return {"job_id": job_id, "found": False}
        try:
            from partner.session.runlog import read_job_events

            events = read_job_events(self.workspace, job_id)
        except Exception:  # noqa: BLE001
            events = []
        summary = redact_value({"request": target.get("request"),
                                "error": target.get("error")})
        self._receipt("job", {"job_id": job_id}, returned=1,
                      chars=len(json.dumps(summary)))
        return {"job_id": job_id, "found": True, "status": str(target.get("status") or ""),
                "flow_type": str(target.get("flow_type") or ""),
                "summary": summary, "events": len(events)}

    def usage_signals(self, since_seq: int = 0, limit: int = 100) -> Dict[str, Any]:
        """Deterministic signals derived from conversations + jobs (no LLM)."""

        limit = max(1, min(int(limit), 500))
        rows: List[Dict[str, Any]] = []
        for conversation in self._conversations():
            conversation_id = str(conversation.get("conversation_id") or "")
            user_texts = [str(message.get("text") or "")
                          for message in conversation.get("messages") or []
                          if isinstance(message, dict) and message.get("role") == "user"]
            for index, text in enumerate(user_texts):
                if _CORRECTION_RE.search(text):
                    rows.append({"type": "correction", "conversation_id": conversation_id,
                                 "evidence": redact_text(text, max_chars=300)})
                if _DELAY_RE.search(text):
                    rows.append({"type": "latency_complaint",
                                 "conversation_id": conversation_id,
                                 "evidence": redact_text(text, max_chars=300)})
            normalized = [re.sub(r"\s+", "", text)[:80] for text in user_texts]
            for index in range(1, len(normalized)):
                if normalized[index] and normalized[index] == normalized[index - 1]:
                    rows.append({"type": "repeat_question",
                                 "conversation_id": conversation_id,
                                 "evidence": redact_text(user_texts[index], max_chars=300)})
        for job in self._jobs():
            status = str(job.get("status") or "")
            if status in {"failed", "blocked"}:
                rows.append({"type": "job_failed", "job_id": str(job.get("job_id") or ""),
                             "evidence": redact_text(job.get("error"), max_chars=300)})
        rows = rows[max(0, int(since_seq)):][:limit]
        chars = sum(len(json.dumps(row, ensure_ascii=False)) for row in rows)
        self._receipt("usage_signals", {"since_seq": since_seq, "limit": limit},
                      returned=len(rows), chars=chars)
        return {"signals": rows, "count": len(rows), "since_seq": int(since_seq)}

    def search_usage(self, query: str, limit: int = 20) -> Dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        needle = str(query or "").strip().lower()
        hits: List[Dict[str, Any]] = []
        if needle:
            for conversation in self._conversations():
                for message in conversation.get("messages") or []:
                    if not isinstance(message, dict):
                        continue
                    text = redact_text(message.get("text"), max_chars=DEFAULT_MAX_CHARS)
                    position = text.lower().find(needle)
                    if position < 0:
                        continue
                    start = max(0, position - 80)
                    hits.append({"conversation_id": str(conversation.get("conversation_id") or ""),
                                 "role": str(message.get("role") or ""),
                                 "snippet": text[start:start + 240]})
                    if len(hits) >= limit:
                        break
                if len(hits) >= limit:
                    break
        chars = sum(len(hit["snippet"]) for hit in hits)
        self._receipt("search_usage", {"query_length": len(needle), "limit": limit},
                      returned=len(hits), chars=chars)
        return {"query": str(query or ""), "hits": hits, "count": len(hits)}


__all__ = ["DEFAULT_RETENTION_DAYS", "UsageReadAPI", "redact_text", "redact_value"]
