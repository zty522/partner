"""Governed user signals: preferences, needs, capability gaps, outcome feedback.

Signals are captured with an explicit consent scope and privacy level; raw chat
is never required.  Only signals whose consent includes product improvement may
feed change proposals.  Records are chained with a hash for auditability.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SIGNAL_REL = Path("state") / "user_signals" / "signals.jsonl"
KINDS = ("preference", "need", "capability_gap", "outcome_feedback", "interaction_feedback")
INTERACTION_SIGNAL_TYPES = ("dissatisfaction", "correction", "reask", "silence", "thumbs_down")
CONSENT_SCOPES = ("none", "improve", "personalize", "both")
PRIVACY_LEVELS = ("private", "workspace", "public_safe")
_SECRET_PATTERNS = (
    re.compile(r"/(?:home|root|export|private)/[^\s\"']+"),
    re.compile(r"[A-Za-z]:\\\\[^\s\"']+"),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{8,}"),
)


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / SIGNAL_REL


def _hash(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _sanitize(text: str) -> str:
    value = str(text or "").strip()[:2000]
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    return value


def _last_hash(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            return str(json.loads(line).get("hash") or "")
        except ValueError:
            continue
    return ""


def record_signal(workspace: str | Path, kind: str, summary: str, *,
                  user_scope: str = "workspace", consent: str = "none",
                  privacy: str = "private", source: str = "user",
                  evidence_refs: Iterable[str] = (),
                  metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Append one governed signal; returns the stored record."""

    kind = str(kind or "").strip().lower()
    consent = str(consent or "none").strip().lower()
    privacy = str(privacy or "private").strip().lower()
    if kind not in KINDS:
        return {"ok": False, "reason": f"unknown signal kind: {kind}"}
    if consent not in CONSENT_SCOPES:
        return {"ok": False, "reason": f"unknown consent scope: {consent}"}
    if privacy not in PRIVACY_LEVELS:
        return {"ok": False, "reason": f"unknown privacy level: {privacy}"}
    text = _sanitize(summary)
    if not text:
        return {"ok": False, "reason": "empty signal summary"}
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "id": f"sig_{uuid.uuid4().hex[:12]}",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
        "summary": text,
        "user_scope": _sanitize(user_scope) or "workspace",
        "consent": consent,
        "consent_improve": consent in {"improve", "both"},
        "consent_personalize": consent in {"personalize", "both"},
        "privacy": privacy,
        "source": _sanitize(source) or "user",
        "evidence_refs": [str(value) for value in evidence_refs][:10],
        "metadata": dict(metadata or {}),
        "prev_hash": _last_hash(path),
    }
    record["hash"] = _hash({key: value for key, value in record.items() if key != "hash"})
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True, "signal": record}


def record_interaction_signal(workspace: str | Path, signal_type: str, summary: str, *,
                              review_class: str = "", case_id: str = "",
                              conversation_id: str = "", message_id: str = "",
                              source: str = "review_scan",
                              consent: str = "improve", privacy: str = "workspace",
                              user_scope: str = "workspace",
                              metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Record a review-layer interaction signal in the existing signal pool.

    This is an extension of ``record_signal``: same file, same consent/privacy
    semantics and the same hash chain.  ``signal_type`` distinguishes
    dissatisfaction / correction / reask / silence / thumbs_down; review
    classes and cases remain traceable via ``metadata``.
    """

    kind = str(signal_type or "").strip().lower()
    if kind not in INTERACTION_SIGNAL_TYPES:
        return {"ok": False, "reason": f"unknown interaction signal type: {kind}"}
    extra = dict(metadata or {})
    extra.update({"signal_type": kind, "review_source": "interaction_feedback"})
    if review_class:
        extra["review_class"] = str(review_class)
    if case_id:
        extra["case_id"] = str(case_id)
    if conversation_id:
        extra["conversation_id"] = str(conversation_id)
    if message_id:
        extra["message_id"] = str(message_id)
    result = record_signal(workspace, "interaction_feedback", summary,
                           user_scope=user_scope, consent=consent, privacy=privacy,
                           source=source, metadata=extra)
    if result.get("ok"):
        result["signal_type"] = kind
    return result


def list_interaction_signals(workspace: str | Path, *, limit: int = 1000) -> List[Dict[str, Any]]:
    return [row for row in list_signals(workspace, kind="interaction_feedback", limit=limit)
            if isinstance(row, dict)]


def list_signals(workspace: str | Path, *, kind: str = "", limit: int = 200) -> List[Dict[str, Any]]:
    path = _path(workspace)
    if not path.is_file():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines[-max(1, int(limit)):]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if kind and str(row.get("kind") or "") != str(kind):
            continue
        rows.append(row)
    return rows


def aggregate_needs(workspace: str | Path, *, min_count: int = 2) -> List[Dict[str, Any]]:
    """Aggregate consented need/gap signals by explicit need_key."""

    groups: Dict[str, Dict[str, Any]] = {}
    for row in list_signals(workspace, limit=1000):
        if not row.get("consent_improve"):
            continue
        if str(row.get("kind") or "") not in {"need", "capability_gap"}:
            continue
        key = str((row.get("metadata") or {}).get("need_key") or "").strip()
        if not key:
            continue
        group = groups.setdefault(key, {"need_key": key, "count": 0, "users": set(),
                                        "examples": [], "evidence_refs": []})
        group["count"] += 1
        group["users"].add(str(row.get("user_scope") or "workspace"))
        if len(group["examples"]) < 3:
            group["examples"].append(row.get("summary"))
        group["evidence_refs"].extend(str(value) for value in row.get("evidence_refs") or [])
    result = []
    for group in groups.values():
        if group["count"] < max(1, int(min_count)):
            continue
        group["users"] = sorted(group["users"])
        group["evidence_refs"] = sorted(set(group["evidence_refs"]))[:10]
        result.append(group)
    return sorted(result, key=lambda row: -row["count"])


def summarize_preferences(workspace: str | Path, user_scope: str = "") -> Dict[str, Any]:
    """Latest consented preference per preference_key (personalization scope)."""

    latest: Dict[str, Dict[str, Any]] = {}
    for row in list_signals(workspace, kind="preference", limit=1000):
        if not row.get("consent_personalize"):
            continue
        if user_scope and str(row.get("user_scope") or "") != str(user_scope):
            continue
        meta = row.get("metadata") or {}
        key = str(meta.get("preference_key") or "").strip()
        if not key:
            continue
        latest[key] = {"value": meta.get("value"), "summary": row.get("summary"),
                       "at": row.get("at"), "user_scope": row.get("user_scope")}
    return {"preferences": latest, "count": len(latest)}


__all__ = ["CONSENT_SCOPES", "INTERACTION_SIGNAL_TYPES", "KINDS", "PRIVACY_LEVELS", "SIGNAL_REL",
           "aggregate_needs", "list_interaction_signals", "list_signals",
           "record_interaction_signal", "record_signal", "summarize_preferences"]
