"""Model-history projection: delegate to the single session projection.

The canonical implementation lives in ``partner.session.projection``; this
module exists so job/usage readers can depend on one projection package without
re-implementing the rule "thinking drafts never enter model history".
"""
from __future__ import annotations

from typing import Any, Dict, List

from partner.session.projection import model_messages


def history_from_events(events: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    return [{"role": str(row.get("role")), "text": str(row.get("content") or row.get("text") or "")}
            for row in model_messages(events)]


def history_from_conversation(conversation: Dict[str, Any]) -> List[Dict[str, str]]:
    """Legacy conversation JSON fallback (when no session log exists)."""

    history: List[Dict[str, str]] = []
    for message in (conversation or {}).get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role not in {"user", "assistant"}:
            continue
        if role == "assistant" and str(message.get("status") or "") == "thinking":
            continue
        text = str(message.get("text") or "").strip()
        if text:
            history.append({"role": role, "text": text})
    return history


__all__ = ["history_from_conversation", "history_from_events"]
