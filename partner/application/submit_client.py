"""In-process submission helper used by runtime event handlers.

Historically this lived in ``scripts/messaging/partner_submit.py`` as a CLI
wrapper.  The web console is now the only user entry, so the messaging scripts
were removed; the reusable part (``SubmitPayload`` + ``submit``, which simply
calls ``partner.application.orchestrator.orchestrate_submit``) moved here so
event handlers and the runtime supervisor can keep submitting work in-process.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from partner.application.orchestrator import (
    IdempotencyConflict, IdempotencyScopeError, NotYetOwned,
    UnauthorisedInstanceError,
)


@dataclass(frozen=True)
class SubmitPayload:
    instance: str
    sender_id: str
    sender_name: str
    message: str
    reply_to: str
    conversation_id: str | None
    project_id: str | None
    mode: str | None
    scope: str | None
    request_id: str | None
    recipient_ref: str | None
    constraints_file: str | None
    execution_constraints: dict
    attachments_signature: list = field(default_factory=list)
    subject_allowed_instances: list = field(default_factory=list)
    subject_id: str = ""
    # direct_answer=True means "this submission is a direct answer, do not
    # use the idempotency machinery even if a request_id is supplied".
    direct_answer: bool = False


def _channel_for(reply_to: str) -> str:
    """The web console is the only delivery surface (legacy values map to web)."""
    return "web"


def submit(payload: SubmitPayload, workspace_root: str) -> dict:
    """Call the unified orchestrator.  Returns a dict-shaped result."""
    from partner.application.orchestrator import orchestrate_submit
    try:
        result = orchestrate_submit(
            workspace_root=workspace_root,
            text=payload.message,
            channel=_channel_for(payload.reply_to),
            sender_id=payload.sender_id,
            sender_name=payload.sender_name,
            persona_hint=payload.instance,
            project_id=payload.project_id or "",
            mode=payload.mode or "",
            scope=payload.scope or "",
            execution_constraints=payload.execution_constraints,
            attachments=None,
            report_policy="milestone",
            request_id=None if payload.direct_answer else payload.request_id,
            recipient_ref=payload.recipient_ref,
            subject_allowed_instances=payload.subject_allowed_instances,
            subject_id=payload.subject_id,
            attachments_signature=payload.attachments_signature,
        )
    except IdempotencyConflict:
        raise
    except (IdempotencyScopeError, NotYetOwned):
        # In-progress replay / owner-token mismatch — caller can retry.
        raise
    except UnauthorisedInstanceError:
        raise
    return {
        "job_id": result.job_id,
        "assigned_instance": result.assigned_instance,
        "persona_hint": result.persona_hint,
        "project_id": result.project_id,
        "status": result.status,
        "route": result.route,
        "request_id": result.request_id,
        "fingerprint": result.fingerprint,
        "owner_token": result.owner_token,
        "was_idempotent_hit": result.was_idempotent_hit,
    }


__all__ = ["SubmitPayload", "submit"]
