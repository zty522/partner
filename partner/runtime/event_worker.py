"""Production Event worker (shared-mode pool).

The class is assembled from single-responsibility mixins (claim, task graph,
sweeps, lifecycle, checkpoint, iteration); this module keeps the constructor
and the public entry point.  Split 2026-12-10 - behaviour unchanged.
"""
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

from partner.runtime.worker_claim import ClaimMixin
from partner.runtime.worker_checkpoint import CheckpointMixin
from partner.runtime.worker_iteration import IterationMixin
from partner.runtime.worker_lifecycle import LifecycleMixin
from partner.runtime.worker_sweeps import SweepMixin
from partner.runtime.worker_taskgraph import TaskGraphMixin
from partner.runtime.worker_support import (  # noqa: F401 - re-exported
    EventContext, _SCHEDULER_DISABLE_VALUES, _agent_config, _file_sha256,
    _has_live_other_lease, _is_placeholder_job, _root,
    _scheduler_mode_enabled,
)


logger = logging.getLogger("partner.runtime.event_worker")


class EventWorker(ClaimMixin, TaskGraphMixin, SweepMixin, LifecycleMixin,
                  CheckpointMixin, IterationMixin):
    """One worker slot: claims Jobs/tasks, drives Event Flows, records state."""

    def __init__(self, workspace: str | os.PathLike, instance_id: str,
                 shared_mode: bool = False, root_job_id: str = ""):
        self.root = _root(workspace)
        self.instance_id = str(instance_id)
        self.shared_mode = bool(shared_mode)
        #: Bounded diagnostic mode: this worker may only ever take that one root Job
        #: (or a Job of the same Event Flow), so a single message can be consumed
        #: without draining the global queue.
        self.root_job_id = str(root_job_id or "")
        self.instance_workspace = self.root / "instances" / self.instance_id
        config = _agent_config(self.root, self.instance_workspace)
        self.agent_model = str(config.get("model") or "")
        # Lazy imports keep the kernel import graph acyclic: adapters are a
        # capability provider and event_flows is a data/flow layer above this
        # runtime.  Both are resolved at worker start, never at module import.
        from partner.kernel import ports as _ports
        from partner.kernel.ports import flow_registry as _build_flow_registry

        self.adapter = _ports.create_adapter(
            str(config.get("backend") or "hermes"), str(self.instance_workspace),
            model=config.get("model"), provider=config.get("provider"),
        )
        self.catalog = build_catalog(workspace=self.root)
        self.flows = _build_flow_registry(workspace=self.root)
        self.store = EventFlowStore(self.root)
        self.controller = EventFlowController(self.store)
        self.ledger = EventLedger(self.root)
        self.runner = EventFlowRunner(
            catalog=self.catalog, ledger=self.ledger, controller=self.controller)
        self.jobs_dir = self.root / "state/application/jobs"
        self.lock_dir = self.jobs_dir / "_locks"
        self._lock_held: str | None = None
        self._stopping = False
        # (task graph step 8, P1 2026-12-09) Default dispatch path: shared workers
        # claim ready task-graph tasks with a durable lease.  The single-owner
        # guard (per-Job `claim_job` fencing taken on top of the task lease) makes
        # this safe even for a mixed fleet; `PARTNER_TASK_SCHEDULER=0` falls back
        # to the Job JSON queue.  Bounded diagnostic workers keep the queue path.
        self.scheduler_mode = _scheduler_mode_enabled(self.shared_mode)
        self._scheduler_lease = None
        if self.shared_mode:
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            self._cleanup_stale_locks()
        # Install index fast-paths (idempotent, safe to call per worker).
        try:
            from partner.kernel import storage as _storage
            _storage.install_worker_patches()
        except Exception:
            pass  # fall back to legacy readers if index DB is not yet built

    def stop(self, *_args: Any) -> None:
        self._stopping = True



def run_instance_event_worker(workspace: str, instance_id: str) -> None:
    asyncio.run(EventWorker(workspace, instance_id).run_forever())
