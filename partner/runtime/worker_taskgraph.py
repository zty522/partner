"""EventWorker mixin: worker_taskgraph (split 2026-12-10).

Methods moved verbatim out of ``partner/runtime/event_worker.py``; the
assembled class is unchanged.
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

from partner.runtime.worker_support import (
    EventContext, _SCHEDULER_DISABLE_VALUES, _agent_config,
    _file_sha256, _has_live_other_lease, _is_placeholder_job, _root,
    _scheduler_mode_enabled,
)


logger = logging.getLogger("partner.runtime.event_worker")


class TaskGraphMixin:
    """EventWorker methods for worker_taskgraph."""

    def _load_job(self, path: Path) -> JobRecord | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            fields = JobRecord.__dataclass_fields__
            return JobRecord(**{key: value for key, value in raw.items() if key in fields})
        except (OSError, TypeError, ValueError):
            return None

    def _save_job(self, job: JobRecord) -> None:
        job.updated_at = __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat()
        path = self.jobs_dir / f"{job.job_id}.json"
        # Unique tmp suffix (pid) so concurrent workers never collide on the
        # same temporary path — the previous shared ".tmp" name caused
        # FileNotFoundError races when two workers wrote the same job.
        temporary = path.with_suffix(f".tmp.{os.getpid()}")
        temporary.write_text(json.dumps(job.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
        # (task graph step 3) Mirror terminal Jobs into the durable task graph.
        # Additive and best-effort: the Job stays the executor.
        if job.status in {"completed", "failed", "cancelled"}:
            try:
                self._task_graph_bridge().sync_terminal(job)
            except Exception:
                logger.debug("task graph sync skipped for %s", job.job_id, exc_info=True)

    def _task_graph_bridge(self):
        """Lazy one-node task-graph bridge (task graph step 3, best-effort)."""
        bridge = getattr(self, "_task_bridge", None)
        if bridge is None:
            from partner.kernel.ports import job_task_bridge
            bridge = self._task_bridge = job_task_bridge(self.root)
        return bridge

    def _task_scheduler(self):
        """Lazy task-graph scheduler with a durable lease (task graph step 8)."""
        scheduler = getattr(self, "_scheduler_obj", None)
        if scheduler is None:
            from partner.kernel.ports import task_scheduler_factory

            scheduler = self._scheduler_obj = task_scheduler_factory(
                self.root,
                worker_id=f"{self.instance_id}-{os.getpid()}",
                lease_seconds=120,
            )
        return scheduler

    def _task_status_for_job(self, job: JobRecord) -> str:
        return {
            "completed": "succeeded",
            "failed": "failed",
            "cancelled": "cancelled",
            "paused": "ready",
        }.get(job.status, "ready")

    def _seed_queued_jobs(self) -> int:
        """Mirror Jobs still waiting in the JSON queue into the task graph."""
        scheduler = self._task_scheduler()
        seeded = 0
        for job, _path in self._queue_jobs():
            if not job or not job.flow_id:
                continue
            if job.status not in {"queued", "dispatched", "running"}:
                continue
            try:
                if scheduler.graph(job.job_id) is not None:
                    continue
                scheduler.seed_from_job(job)
                seeded += 1
            except Exception:  # noqa: BLE001 - seeding is best-effort
                logger.debug("task graph seed skipped for %s", job.job_id, exc_info=True)
        return seeded

    def _claim_scheduled_job(self) -> JobRecord | None:
        """Claim one ready task-graph task and load the Job it mirrors."""
        scheduler = self._task_scheduler()
        lease = scheduler.claim_next()
        if lease is None:
            return None
        if lease.task_id != lease.root_job_id:
            # (P2b/P3b, 2026-12-10) A non-root node of a scheduler-dispatched
            # graph is executed here, not as a whole Job.
            self._execute_graph_node(lease)
            return None
        job = self._load_job(self.jobs_dir / f"{lease.root_job_id}.json")
        if job is None:
            try:
                scheduler.complete(
                    lease, status="failed",
                    error=f"job record missing for {lease.root_job_id}",
                )
            except Exception:  # noqa: BLE001
                logger.debug("scheduler completion failed for %s", lease.root_job_id, exc_info=True)
            return None
        # (2026-12-09) Single-owner guard across both claim paths.  A task-graph
        # lease only serialises scheduler-mode workers; the queue path claims the
        # same Job through the authoritative per-Job lease (`claim_job`, fencing
        # token).  Without taking that lease too, a mixed fleet could run one Job
        # twice: the task graph and the Job mirror would each have an owner.  A
        # conflict here means another worker already owns the Job, so give the
        # task back instead of leaving it stuck in ``running``.
        if not self._try_acquire_lock(job.job_id):
            logger.debug("task graph: job %s is already claimed by another worker",
                         job.job_id)
            try:
                scheduler.release(lease)
            except Exception:  # noqa: BLE001 - lease expiry is the fallback
                logger.debug("scheduler release failed for %s", lease.root_job_id, exc_info=True)
            return None
        self._lock_held = job.job_id
        self._scheduler_lease = lease
        if job.status in {"queued", "dispatched"}:
            job.status = "running"
            try:
                self._save_job(job)
            except Exception:  # noqa: BLE001
                logger.debug("job save skipped for %s", job.job_id, exc_info=True)
        return job

    def _execute_graph_node(self, lease: Any) -> None:
        """Execute one claimed non-root graph node and complete its task (P2b)."""
        scheduler = self._task_scheduler()
        bridge = self._task_graph_bridge()
        graph = bridge.store.load_task_graph(lease.root_job_id)
        if graph is None:
            try:
                scheduler.complete(lease, status="failed",
                                   error=f"graph missing for {lease.root_job_id}")
            except Exception:  # noqa: BLE001
                logger.debug("node completion failed for %s", lease.root_job_id, exc_info=True)
            return
        try:
            task = graph.get(lease.task_id)
        except Exception:  # noqa: BLE001 - task vanished
            try:
                scheduler.complete(lease, status="failed", error="task missing")
            except Exception:  # noqa: BLE001
                pass
            return
        from partner.runtime.graph_node import execute_claimed_node

        result = execute_claimed_node(
            workspace=self.root, scheduler=scheduler, bridge=bridge,
            lease=lease, task=task, model=self.agent_model,
            on_lease_lost=self._mark_node_lease_lost,
        )
        if result.get("lease_lost"):
            self._lease_lost = True

    def _mark_node_lease_lost(self) -> None:
        self._lease_lost = True

    def _finish_scheduled_job(self, job: JobRecord) -> None:
        """Finish the claimed task-graph task with the Job's terminal status."""
        lease = self._scheduler_lease
        self._scheduler_lease = None
        if lease is None:
            return
        from partner.kernel.tasks import TaskEvidence
        if not job.finished_at:
            from datetime import datetime, timezone
            job.finished_at = datetime.now(timezone.utc).isoformat()

        try:
            self._task_scheduler().complete(
                lease,
                status=self._task_status_for_job(job),
                output={
                    "status": job.status,
                    "flow_type": job.flow_type,
                    "error": job.error,
                    "finished_at": job.finished_at,
                },
                evidence=TaskEvidence(
                    model_calls=int(job.intent_model_calls or 0),
                    notes=f"flow_id={job.flow_id}; catalog={job.event_catalog_version or ''}",
                ),
                error=job.error,
            )
        except Exception:  # noqa: BLE001 - never kill the loop over bookkeeping
            logger.debug("scheduler completion failed for %s", job.job_id, exc_info=True)

    def _write_terminal_trace(self, job: JobRecord) -> None:
        """Project the authoritative terminal Job/Flow state for operators."""
        try:
            state = self.store.load(job.flow_id)
            from partner.runtime.event_run_log import EventRunLog
            final_outputs = {
                node_id: state.node_outputs.get(node_id, {})
                for node_id in (state.completed_node_ids[-3:] + state.failed_node_ids[-3:])
            }
            EventRunLog(self.root, job.job_id).terminal(
                status=job.status, flow_id=state.flow_id,
                flow_type=state.flow_type, error=job.error,
                completed_nodes=state.completed_node_ids,
                failed_nodes=state.failed_node_ids,
                skipped_nodes=state.skipped_node_ids,
                final_outputs=final_outputs,
            )
        except Exception:
            # The projection cannot change the business terminal state.
            logger.exception("terminal run trace projection failed for %s", job.job_id)
        try:
            if job.status == "completed":
                projection_status = "skipped"
            elif job.status == "failed":
                projection_status = "failed"
            else:
                projection_status = "cancelled"
            self._task_graph_bridge().finish_projection(job, status=projection_status)
        except Exception:
            logger.debug("task graph projection close skipped for %s", job.job_id,
                         exc_info=True)
        try:
            contract = job.intent_contract if isinstance(job.intent_contract, dict) else {}
            conversation_id = str(contract.get("web_conversation_id") or "")
            if conversation_id and int(contract.get("continuation_round") or 0) > 1:
                from partner.runtime.continuation_outbox import record

                record(self.root, conversation_id, job.job_id,
                       int(contract.get("continuation_round") or 0))
        except Exception:  # noqa: BLE001 - chat projection must not affect terminal job
            logger.debug("continuation chat projection skipped for %s", job.job_id, exc_info=True)
        if job.status == "failed":
            try:
                from partner.kernel.ports import auto_lab_runtime

                auto_lab_runtime()(
                    self.root, job_id=job.job_id, status=job.status,
                    project_id=str(job.project_id or ""),
                    flow_type=str(job.flow_type or ""))
            except Exception:  # noqa: BLE001 - auto-lab must never affect terminal delivery
                logger.debug("runtime auto-lab hook skipped", exc_info=True)

    def _repair_terminal_task_graphs(self, limit: int = 200) -> int:
        bridge = self._task_graph_bridge()
        from partner.kernel import storage as _storage

        repo = _storage.job_repository(self.root)
        repaired = 0
        try:
            graphs = bridge.store.list_graphs(limit=limit)
        except Exception:
            return 0
        for graph in graphs:
            job_id = str(graph.root_job_id or "")
            if not job_id:
                continue
            record = repo.get_record(job_id) or {}
            try:
                if bridge.repair_terminal_job(record):
                    repaired += 1
            except Exception:
                logger.debug("task graph repair skipped for %s", job_id, exc_info=True)
        if repaired:
            logger.info("task graph: repaired %s terminal graph(s)", repaired)
        return repaired

    def _ensure_task_projection(self, job: JobRecord) -> int:
        """Compile the bound flow DAG (and the plan) into the task graph (P2)."""
        from partner.runtime.task_projection import compile_job_projection

        try:
            state = self.store.load(job.flow_id)
            definition = self.flows.get(
                state.flow_type, version=state.definition_version or "")
            return compile_job_projection(self._task_graph_bridge(), job, definition)
        except Exception:
            logger.debug("task projection skipped for %s", job.job_id, exc_info=True)
            return 0

    def _sync_task_projection(self, job: JobRecord) -> int:
        from partner.runtime.task_projection import sync_job_projection

        try:
            state = self.store.load(job.flow_id)
            return sync_job_projection(self._task_graph_bridge(), job, state)
        except Exception:
            logger.debug("task projection sync skipped for %s", job.job_id, exc_info=True)
            return 0

