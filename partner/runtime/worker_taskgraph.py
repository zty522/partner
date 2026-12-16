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



TERMINAL_JOB_STATUSES = {"completed", "failed", "cancelled"}


def _finalize_terminal_root_task(worker: Any, job: JobRecord) -> None:
    """Mirror an already-terminal Job into its root task (close ready/running ghosts)."""

    try:
        bridge = worker._task_graph_bridge()
        bridge.repair_terminal_job(job)
    except Exception:  # noqa: BLE001 - bookkeeping must not kill the loop
        logger.debug("terminal root repair skipped for %s", getattr(job, "job_id", ""),
                     exc_info=True)


def _job_waiting_on_background_action(worker: Any, job: JobRecord) -> bool:
    """True when a running Job is waiting on a live durable action or next check."""

    flow_id = str(getattr(job, "flow_id", "") or "")
    if not flow_id:
        return False
    store = getattr(worker, "store", None)
    root = getattr(worker, "root", None)
    if store is None or root is None:
        return False
    try:
        state = store.load(flow_id)
    except Exception:  # noqa: BLE001 - missing/corrupt flow is handled by the run path
        return False
    control = Path(root) / "state/application/controls" / f"{job.job_id}.json"
    if control.exists():
        return False
    try:
        next_check_at = float(getattr(state, "next_check_at", 0) or 0)
    except (TypeError, ValueError):
        next_check_at = 0.0
    if next_check_at > time.time():
        return True
    waiting = str(getattr(state, "waiting_task_id", "") or "")
    if waiting.startswith("action_"):
        from partner.runtime.background_actions import BackgroundActions, TERMINAL
        manager = BackgroundActions(root)
        task_path = manager.directory / waiting / "task.json"
        if task_path.exists():
            try:
                if manager.inspect(waiting).get("status") not in TERMINAL:
                    return True
            except Exception:  # noqa: BLE001 - an unreadable task is not a reason to spin
                return True
    return False


def _job_has_live_other_lease(worker: Any, job_id: str) -> bool:
    """Whether another live worker owns the authoritative per-Job lease."""

    try:
        from partner.kernel import storage as _storage

        record = _storage.job_repository(worker.root).get_record(job_id) or {}
    except Exception:  # noqa: BLE001 - no index DB: fall back to the file lock path
        return False
    owner = str(record.get("lease_owner") or "")
    if not owner:
        return False
    try:
        expiry = float(record.get("lease_expiry") or 0.0)
    except (TypeError, ValueError):
        expiry = 0.0
    if expiry <= time.time():
        return False
    mine = str(getattr(worker, "_db_lease_owner", "") or "")
    return owner != mine


def _scheduler_task_claimable(worker: Any, task: Any) -> bool:
    """Claim filter for the Job worker: only active Jobs, never terminal ghosts.

    Terminal Jobs' root tasks are closed here (not claimed and re-released, which
    was the FIFO head-of-line starvation loop).  Running Jobs waiting on a live
    background action and Jobs whose next check is in the future are skipped
    without touching the scheduler lease; another worker's live Job lease is
    also skipped.  Non-root projection nodes are never Job work.
    """

    root_job_id = str(getattr(task, "root_job_id", "") or "")
    task_id = str(getattr(task, "task_id", "") or "")
    if task_id != root_job_id:
        try:
            graph = worker._task_graph_bridge().store.load_task_graph(root_job_id)
            scheduled = str(((graph.metadata or {}) if graph is not None else {}).get("execution") or "") == "scheduled"
        except Exception:  # noqa: BLE001
            scheduled = False
        return bool(scheduled and not (getattr(task, "metadata", {}) or {}).get("projection"))
    job = worker._load_job(worker.jobs_dir / f"{root_job_id}.json")
    if job is None:
        return True  # let the claim path fail the missing-job task once
    if job.status in TERMINAL_JOB_STATUSES:
        _finalize_terminal_root_task(worker, job)
        return False
    if job.status not in {"queued", "dispatched", "running"}:
        return False
    if _job_has_live_other_lease(worker, job.job_id):
        return False
    task_meta = getattr(task, "metadata", None) or {}
    try:
        backoff_until = float(task_meta.get("claim_backoff_until") or 0.0)
    except (TypeError, ValueError):
        backoff_until = 0.0
    if backoff_until > time.time():
        return False
    if job.status == "running" and _job_waiting_on_background_action(worker, job):
        return False
    return True


def _close_projection_nodes(worker: Any, graph: Any) -> int:
    """Terminalise non-schedulable flow projection nodes left ready/running.

    These mirrors are driven by the Job/Flow, never by the task scheduler; an
    old worker that claimed one failed with ``unsupported step kind: flow``.
    Closing them here prevents any future claim and makes the terminal state
    explicit.  Already-terminal nodes are left untouched.
    """

    if str((graph.metadata or {}).get("execution") or "") == "scheduled":
        return 0
    from partner.kernel.tasks import TERMINAL_TASK_STATUSES
    closed = 0
    for task in list(graph.tasks.values()):
        if task.task_id == task.root_job_id:
            continue
        meta = task.metadata or {}
        if not meta.get("projection") and str(getattr(task, "kind", "")) != "flow":
            continue
        if task.status in TERMINAL_TASK_STATUSES:
            continue
        try:
            if task.status == "running":
                task.transition("failed",
                                error="unsupported step kind: flow (projection node closed)")
            elif task.status in {"pending", "blocked", "ready"}:
                task.transition("skipped",
                                error="projection node closed; not scheduled work")
            else:
                continue
            closed += 1
        except Exception:  # noqa: BLE001 - best-effort close
            continue
    if closed:
        try:
            graph.refresh_readiness()
            worker._task_graph_bridge().store.save_task_graph(graph)
        except Exception:  # noqa: BLE001
            pass
    return closed


class TaskGraphMixin:
    """EventWorker methods for worker_taskgraph."""

    def _load_job(self, path: Path) -> JobRecord | None:
        raw = None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            raw = None
        if raw is None:
            # The JSON projection is written asynchronously after the SQLite
            # record; a freshly submitted Job can be claimable from the task
            # graph before its projection file exists.  The DB is authoritative.
            try:
                from partner.kernel import storage

                raw = storage.job_repository(self.root).get_record(path.stem)
            except Exception:  # noqa: BLE001 - no DB in isolated unit tests
                raw = None
        if not isinstance(raw, dict):
            return None
        try:
            fields = JobRecord.__dataclass_fields__
            return JobRecord(**{key: value for key, value in raw.items() if key in fields})
        except (TypeError, ValueError):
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
        # dispatch="job" + task_filter: skip terminal/running-waiting/other-owner
        # Jobs *before* taking a scheduler lease, so the old claim->release ->
        # ready FIFO spin can no longer starve later Jobs.
        try:
            lease = scheduler.claim_next(
                dispatch="job", task_filter=lambda task: _scheduler_task_claimable(self, task))
        except TypeError:
            # Backward-compatible with lightweight scheduler stubs that predate
            # the task_filter/dispatch hooks; production TaskScheduler always
            # takes the filtered path above.
            try:
                lease = scheduler.claim_next(dispatch="job")
            except TypeError:
                lease = scheduler.claim_next()
        if lease is None:
            return None
        if lease.task_id != lease.root_job_id:
            # (P2b/P3b, 2026-12-10) A non-root node of a scheduler-dispatched
            # graph is executed here, not as a whole Job.
            graph = self._task_graph_bridge().store.load_task_graph(lease.root_job_id)
            task = graph.get(lease.task_id) if graph is not None else None
            meta = (getattr(task, "metadata", None) or {}) if task is not None else {}
            if meta.get("projection") or (task is not None and str(getattr(task, "kind", "")) == "flow"):
                try:
                    scheduler.complete(
                        lease, status="failed",
                        error="unsupported step kind: flow (projection node is not schedulable)",
                    )
                except Exception:  # noqa: BLE001 - fall through to return
                    pass
                return None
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
        if job.status in TERMINAL_JOB_STATUSES:
            # A terminal Job's root task must be closed, not left ready/claimed.
            try:
                scheduler.complete(
                    lease, status=self._task_status_for_job(job),
                    output={"status": job.status, "flow_type": job.flow_type,
                            "error": job.error, "finished_at": job.finished_at},
                    error=job.error or "",
                )
            except Exception:  # noqa: BLE001
                _finalize_terminal_root_task(self, job)
            return None
        if job.status not in {"queued", "dispatched", "running"}:
            try:
                scheduler.release(lease)
            except Exception:  # noqa: BLE001
                pass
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
            # Short per-task backoff breaks a claim->release hot loop even when
            # the conflict is a lock-file race that the DB lease filter cannot
            # see yet.  The root task stays ready; the next poll after the
            # backoff may claim it normally.
            try:
                graph = self._task_graph_bridge().store.load_task_graph(job.job_id)
                task = graph.get(job.job_id) if graph is not None else None
                if task is not None:
                    task.metadata = {**(task.metadata or {}),
                                     "claim_backoff_until": time.time() + 5.0}
                    self._task_graph_bridge().store.save_task_graph(graph)
            except Exception:  # noqa: BLE001 - backoff is best-effort
                pass
            return None
        if job.status in TERMINAL_JOB_STATUSES or (
                job.status == "running" and _job_waiting_on_background_action(self, job)):
            # Race: another worker/terminal state appeared between the filter
            # and the authoritative Job lease.  Give both leases back once.
            try:
                self._release_claim()
            finally:
                try:
                    scheduler.release(lease)
                except Exception:  # noqa: BLE001
                    pass
            if job.status in TERMINAL_JOB_STATUSES:
                _finalize_terminal_root_task(self, job)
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
        if getattr(self, "_lease_lost", False):
            # The DB lease is gone; do not complete/requeue the task graph here.
            # Leave it to lease-expiry recovery so another worker cannot replay
            # the same non-idempotent work while the old handler thread drains.
            logger.warning(
                "scheduler task %s for job %s left to lease recovery after lease loss",
                getattr(lease, "task_id", ""), getattr(job, "job_id", ""),
            )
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
        closed = 0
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
            try:
                closed += _close_projection_nodes(self, graph)
            except Exception:
                logger.debug("projection close skipped for %s", job_id, exc_info=True)
        if repaired:
            logger.info("task graph: repaired %s terminal graph(s)", repaired)
        if closed:
            logger.info("task graph: closed %s unschedulable projection node(s)", closed)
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

