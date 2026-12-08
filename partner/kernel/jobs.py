"""Kernel-level Job contracts.

``JobRecord`` is the durable queue/dispatch contract shared by the worker
runtime, the index fast path and the application layer.  It lives in the
kernel because the runtime (kernel layer) must persist and reload jobs without
importing the product layer (``partner.application``); the application layer
re-exports it for compatibility.

Keep this module dependency-free: dataclasses and typing only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class JobRecord:
    schema_version: int = 1
    job_id: str = ""
    project_id: str = ""
    title: str = ""
    request: str = ""
    route: str = "enqueue_work"
    channel: str = "local"
    sender_id: str = ""
    sender_name: str = ""
    persona_hint: str = ""
    origin_instance: str = ""
    assigned_instance: str = ""
    intake_instance_id: str = ""
    status: str = "queued"
    message_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    report_policy: str = "milestone"
    error: str = ""
    root_event_id: str = ""
    intent_contract_path: str = ""
    intent_contract: dict[str, Any] = field(default_factory=dict)
    intent_model_calls: int = 0
    event_catalog_version: str = ""
    flow_id: str = ""
    flow_type: str = ""
    current_event_id: str = ""
    ready_event_ids: list[str] = field(default_factory=list)
    completed_event_ids: list[str] = field(default_factory=list)
    suspended_flows: list[dict[str, Any]] = field(default_factory=list)
    run_mode: str = "normal"
    benchmark_run_id: str = ""
    benchmark_protocol_id: str = ""
    benchmark_arm_id: str = ""
    checkpoint_policy_ref: str = ""
    evaluation_visibility: str = ""
    # (2026-10-15) Runtime fields were silently dropped because JobRecord was
    # narrower than the fields the runtime writes (49 keys vs 37).  started_at /
    # finished_at / priority / lease_* / next_run_at were erased on every
    # _load_job -> _save_job round-trip, so task records lost their timeline.
    # Align the contract with what the runtime actually persists.
    started_at: str = ""
    finished_at: str = ""
    priority: int = 50
    cancel_requested: int = 0
    revision: int = 0
    next_run_at: float = 0.0
    lease_expiry: float = 0.0
    lease_owner: str = ""
    fencing_token: int = 0
    request_id: str = ""
    request_fingerprint: str = ""
    flow_version: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


__all__ = ["JobRecord"]
