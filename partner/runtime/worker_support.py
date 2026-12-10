"""Shared helpers for the EventWorker mixins (split 2026-12-10)."""
from __future__ import annotations
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from partner.event_fabric import EventFlowController, EventFlowStore, EventLedger, EventSummary, EventRunResult, build_catalog
from partner.event_fabric.runner import EventFlowRunner
from partner.kernel.jobs import JobRecord

logger = logging.getLogger("partner.runtime.event_worker")


def _file_sha256(handle) -> str:
    """SHA-256 of an open binary stream; hashlib.file_digest is 3.11+."""
    if hasattr(hashlib, "file_digest"):
        return hashlib.file_digest(handle, "sha256").hexdigest()
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(65536), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _has_live_other_lease(record: Any, owner: str) -> bool:
    """True when ``record`` carries a live lease owned by a different worker.

    ``_isolate_broken_job`` must never terminalize a Job that another live worker
    is executing; that was the single-owner hole behind duplicate checkpoint
    rejection loops after a restart.
    """
    record = record if isinstance(record, dict) else {}
    lease_owner = str(record.get("lease_owner") or "")
    try:
        expiry = float(record.get("lease_expiry") or 0)
    except (TypeError, ValueError):
        expiry = 0.0
    return bool(lease_owner and lease_owner != str(owner or "") and expiry > time.time())


_SCHEDULER_DISABLE_VALUES = {"0", "false", "no", "off", "queue"}


def _scheduler_mode_enabled(shared_mode: bool, value: str | None = None) -> bool:
    """Whether a shared worker dispatches from the durable task graph (P1).

    (2026-12-09) Task-graph dispatch is now the DEFAULT for shared workers: the
    single-owner guard makes a mixed fleet safe, so the queue scan is no longer
    the primary dispatch path (it stays as seeding/recovery and as the rollback
    switch).  Set ``PARTNER_TASK_SCHEDULER=0|false|no|off|queue`` to force the
    legacy Job-JSON queue path.
    """
    if not shared_mode:
        return False
    raw = str(os.environ.get("PARTNER_TASK_SCHEDULER", "") if value is None else value)
    return raw.strip().lower() not in _SCHEDULER_DISABLE_VALUES


def _root(path: str | os.PathLike) -> Path:
    value = Path(path).expanduser().resolve()
    return value.parent.parent if value.parent.name == "instances" else value


def _agent_config(root: Path, instance_workspace: Path) -> dict[str, Any]:
    for path in (instance_workspace / "partner_config.json", root / "config/partner_config.json"):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value.get("agent"), dict):
                return dict(value["agent"])
        except (OSError, TypeError, ValueError):
            continue
    return {"backend": "hermes"}


def _is_placeholder_job(job: JobRecord) -> bool:
    """Heartbeat / status-answer placeholder jobs rank below real user tasks.

    A placeholder is a message_delivery flow that only answers "what is
    running" (the intent goal is a canned status script).  User tasks carry a
    real original request and must always be claimed first.
    """
    if job.flow_type == "message_delivery":
        return True
    contract = getattr(job, "intent_contract", None) or {}
    if isinstance(contract, dict):
        goal = str(contract.get("original_request") or "").strip()
        if goal.startswith("告诉用户当前任务尚在运行"):
            return True
    return False


@dataclass
class EventContext:
    workspace: str
    instance_workspace: str
    instance_id: str
    project_id: str
    job_id: str
    channel: str
    sender_id: str
    adapter: Any
    # ADR 0100: which entry originally accepted this Job.  Has a default
    # so the dataclass stays usable for legacy callers that don't set it.
    intake_instance_id: str = ""
    job_deadline_epoch: float = 0.0

    @property
    def task_id(self) -> str:
        return self.job_id

    @property
    def working_dir(self) -> str:
        value = Path(self.workspace) / "state/event_runtime/work" / self.job_id
        value.mkdir(parents=True, exist_ok=True)
        return str(value)

    @property
    def task_instance(self) -> Any:
        # Transitional low-level capabilities may read these neutral fields;
        # orchestration never enters TaskInstance/Harness.
        work = Path(self.workspace) / "state/event_runtime/work" / self.job_id
        work.mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            id=self.job_id, task_id=self.job_id, content="",
            workspace=self.workspace, working_dir=str(work), metadata={},
            save=lambda: None, append_log=lambda *_args, **_kwargs: None,
        )
