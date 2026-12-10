"""Capability-seam audit helpers that need session storage (product layer).

Kernel ``cap_events`` stays dependency-free; this module owns Job-session
emission for cap/llm/request (product -> kernel/session imports are allowed).
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict

from partner.kernel.cap_events import CAP_EVENT_TYPES, emit


def emit_for_job(ctx: Any, event_type: str, payload: Dict[str, Any]) -> bool:
    """Append a cap event to the Job's v1 session log (create on demand)."""

    job_id = str(getattr(ctx, "job_id", "") or "")
    workspace = str(getattr(ctx, "workspace", "") or "")
    if not job_id or not workspace:
        return False
    try:
        from partner.session.log import SessionLog
        from partner.session.runlog import session_id_for_job

        session_id = session_id_for_job(job_id)
        try:
            log = SessionLog.open(workspace, session_id)
        except Exception:  # noqa: BLE001 - missing session: create one
            log = SessionLog.create(workspace, title=f"Job {job_id}",
                                    session_id=session_id)
        return emit(log, event_type, payload)
    except Exception:  # noqa: BLE001 - audit is best effort
        return False


def emit_llm_request(ctx: Any, *, purpose: str, prompt: str, model: str = "") -> bool:
    text = str(prompt or "")
    return emit_for_job(ctx, "cap/llm/request", {
        "purpose": str(purpose or ""),
        "prompt_chars": len(text),
        "prompt_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
        "model": str(model or ""),
    })


__all__ = ["CAP_EVENT_TYPES", "emit_for_job", "emit_llm_request"]
