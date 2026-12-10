"""Production Event worker (shared-mode pool).

Read discipline: queue discovery is authoritative via ``JobRepository``
(installed by ``partner.index.worker_patch`` — ``list_by_status`` /
``claim_job`` / ``upsert_from_record``).  The legacy ``os.scandir``
``_queue_jobs`` is a bounded single-directory enumeration kept only as a
fallback when the index DB is unavailable.  No full-tree walk.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib


def _file_sha256(handle) -> str:
    """SHA-256 of an open binary stream; hashlib.file_digest is 3.11+."""
    if hasattr(hashlib, "file_digest"):
        return hashlib.file_digest(handle, "sha256").hexdigest()
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(65536), b""):
        digest.update(chunk)
    return digest.hexdigest()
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


class EventWorker:
    """Execute one instance's queued Jobs, one durable Event at a time."""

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
        from partner.kernel.ports import graph_run_recorder, node_step_executor
        from partner.kernel.tasks import TaskEvidence

        run_scheduled_step = node_step_executor()
        record_scheduled_run = graph_run_recorder()

        stop = threading.Event()

        def heartbeat() -> None:
            while not stop.wait(10):
                try:
                    if not scheduler.renew(lease):
                        self._lease_lost = True
                        return
                except Exception:  # noqa: BLE001
                    self._lease_lost = True
                    return

        thread = threading.Thread(target=heartbeat, daemon=True, name="partner-node-lease")
        thread.start()
        try:
            status, output, evidence, error = run_scheduled_step(
                self.root, task, model=self.agent_model)
        except Exception as exc:  # noqa: BLE001 - a node failure is data
            status, output, evidence, error = (
                "failed", {}, {}, f"{type(exc).__name__}: {exc}")
        finally:
            stop.set()
            thread.join(timeout=5)
        if status not in {"succeeded", "failed", "skipped", "cancelled"}:
            status, error = "failed", f"node executor returned invalid status {status!r}"
        try:
            scheduler.complete(
                lease, status=status, output=output,
                evidence=TaskEvidence(notes=json.dumps(evidence or {}, ensure_ascii=False)[:2000]),
                error=error or "",
            )
        except Exception:  # noqa: BLE001 - lease already lost is fine
            logger.debug("node completion failed for %s", lease.task_id, exc_info=True)
        try:
            fresh = bridge.store.load_task_graph(lease.root_job_id)
            if fresh is not None and fresh.is_complete():
                record_scheduled_run(self.root, lease.root_job_id)
        except Exception:  # noqa: BLE001 - run record is bookkeeping
            logger.debug("scheduled run record skipped for %s", lease.root_job_id, exc_info=True)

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

    def _queue_jobs(self):
        """Discover new jobs each poll without rereading immutable history.

        Terminal records are rechecked within 30 seconds so externally resumed
        jobs remain discoverable. Active records are never cached. Directory
        enumeration also removes deleted entries; this cache is not queue truth.
        """
        cache = getattr(self, '_terminal_job_cache', None)
        if cache is None:
            cache = self._terminal_job_cache = {}
        now = time.monotonic()
        seen = set()
        try:
            with os.scandir(self.jobs_dir) as entries:
                paths = [Path(entry.path) for entry in entries
                         if entry.name.endswith('.json')]
        except FileNotFoundError:
            return
        for path in paths:
            seen.add(path.name)
            previous = cache.get(path.name)
            if previous and now < previous[0]:
                continue
            try:
                stat = path.stat()
                signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            except OSError:
                cache.pop(path.name, None)
                continue
            if previous and previous[1] == signature:
                cache[path.name] = (now + 30, signature)
                continue
            job = self._load_job(path)
            if job and job.status in {'completed', 'failed', 'cancelled'}:
                cache[path.name] = (now + 30, signature)
                continue
            cache.pop(path.name, None)
            if job:
                yield job, path
        for name in cache.keys() - seen:
            del cache[name]

    def _try_acquire_lock(self, job_id: str) -> bool:
        from partner.runtime.background_actions import identity
        with (self.lock_dir / '.claim_gate').open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            self._cleanup_stale_lock(job_id)
            path = self.lock_dir / f"{job_id}.lock"
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, 'w') as handle:
                    json.dump({'pid':os.getpid(), 'ts':time.time(), 'process_start':identity(os.getpid())}, handle)
                return True
            except FileExistsError:
                return False

    def _release_claim(self) -> None:
        if self._lock_held is not None:
            with (self.lock_dir / '.claim_gate').open('a') as gate:
                fcntl.flock(gate, fcntl.LOCK_EX)
                path = self.lock_dir / f"{self._lock_held}.lock"
                try:
                    if json.loads(path.read_text()).get('pid') == os.getpid(): path.unlink(missing_ok=True)
                except (OSError, ValueError): pass
            self._lock_held = None

    def _cleanup_stale_lock(self, job_id: str) -> None:
        lock_path = self.lock_dir / f"{job_id}.lock"
        try:
            with open(lock_path, encoding="utf-8") as f:
                data = json.load(f)
            pid = int(data.get("pid") or 0)
            ts = float(data.get("ts") or 0)
            from partner.runtime.background_actions import identity
            current_identity = identity(pid)
            if not current_identity or (data.get("process_start") and data["process_start"] != current_identity):
                lock_path.unlink(missing_ok=True)
        except (OSError, ValueError, json.JSONDecodeError):
            # corrupt/empty lock — clear it so the job isn't stranded
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _cleanup_stale_locks(self) -> None:
        with (self.lock_dir / '.claim_gate').open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            for path in self.lock_dir.glob('*.lock'):
                self._cleanup_stale_lock(path.stem)

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError, ValueError):
            return False

    def _own_worker_owner(self) -> str:
        """The DB lease owner this worker currently holds ('' when no lease)."""
        return str(getattr(self, "_db_lease_owner", "") or "")

    def _isolate_broken_job(self, job: JobRecord, reason: str) -> None:
        """Fail and record a queued Job whose flow state is unrecoverable.

        Mirrors the failed terminal into the authoritative JobRepository and
        the JSON projection so the queue is clean and the failure is durable
        evidence — never a silent retry loop."""
        try:
            job.status = "failed"
            job.error = reason
            from datetime import datetime, timezone
            job.updated_at = datetime.now(timezone.utc).isoformat()
            from partner.kernel import storage as _storage
            repo = _storage.job_repository(self.root)
            # (2026-12-09) single-owner guard: only isolate a Job that this worker
            # actually owns.  A second worker used to mark another worker's live Job
            # failed, killing a running flow.
            if _has_live_other_lease(repo.get_record(job.job_id),
                                     self._own_worker_owner()):
                logger.warning(
                    "skip isolating job %s: a live lease is held by another worker",
                    job.job_id)
                return
            repo.upsert_from_record(
                job.to_dict(), actor=f"EventWorker.{self.instance_id}",
                projection_path=self.jobs_dir / f"{job.job_id}.json",
            )
        except Exception as exc:
            logger.error("failed to isolate broken job %s: %s", job.job_id, exc)

    def _next_scoped_job(self) -> JobRecord | None:
        """Bounded mode: only the named root Job, or a Job of its own flow.

        ``_queue_jobs`` filters in SQL when ``root_job_id`` is set; the flow check
        below is defence in depth so that an unpatched directory-scan fallback still
        cannot hand back an unrelated Job from the backlog.
        """
        if not self.root_job_id:
            raise RuntimeError("_next_scoped_job requires root_job_id")
        allowed_flow = ""
        try:
            from partner.kernel import storage as _storage
            record = _storage.job_repository(self.root).get_record(self.root_job_id) or {}
            allowed_flow = str(record.get("flow_id") or "")
        except Exception:
            allowed_flow = ""
        candidates = [job for job, _path in self._queue_jobs()
                      if job and job.status in {"queued", "dispatched", "running"}
                      and job.flow_id
                      and (job.job_id == self.root_job_id
                           or (allowed_flow and job.flow_id == allowed_flow))]
        candidates.sort(key=lambda value: value.created_at)
        for job in candidates:
            if self._try_acquire_lock(job.job_id):
                self._lock_held = job.job_id
                return job
        return None

    def next_job(self) -> JobRecord | None:
        if self.root_job_id:
            return self._next_scoped_job()
        # ADR 0100: shared workers pick ANY queued/dispatched/running job
        # from the global queue — they are not bound to one instance's
        # assigned_instance.  They also ignore the instance_scheduler gate
        # (that concept is being retired; workers are resource-scaled).
        if self.shared_mode:
            rows: list[tuple[JobRecord, Path]] = []
            for job, path in self._queue_jobs():
                if (job and job.status in {"queued", "dispatched", "running"}
                        and job.flow_id):
                    rows.append((job, path))
            # User tasks outrank placeholder status-delivery jobs: a real
            # request (any flow_type other than message_delivery, or one with
            # an explicit intent goal) must never wait behind a heartbeat
            # placeholder that only answers "what is running".
            rows.sort(key=lambda pair: (
                1 if _is_placeholder_job(pair[0]) else 0,
                pair[0].created_at))
            for job, _path in rows:
                # Claim before reading mutable Flow state.  On 9p/NTFS the
                # writer's temporary-file replace can expose a brief missing
                # target to an unlocked observer.  The old read-before-claim
                # order let a second worker turn that harmless window into a
                # permanent ``flow_missing`` terminal on the active Job.
                if not self._try_acquire_lock(job.job_id):
                    continue
                self._lock_held = job.job_id
                try:
                    state = self.store.load(job.flow_id)
                except (FileNotFoundError, ValueError, OSError) as exc:
                    # We own the authoritative lease, so no other worker can
                    # be inside a checkpoint for this Job.  A missing Flow is
                    # now a real stale/corrupt queue record rather than an
                    # unlocked observation race.
                    logger.error(
                        "isolate job %s: flow %s missing/corrupt: %s",
                        job.job_id, job.flow_id, exc,
                    )
                    self._isolate_broken_job(job, f"flow_missing:{job.flow_id}")
                    self._release_claim()
                    continue
                control = self.root / "state/application/controls" / f"{job.job_id}.json"
                if state.next_check_at > time.time() and not control.exists():
                    self._release_claim()
                    continue
                if state.waiting_task_id and not control.exists():
                    from partner.runtime.background_actions import BackgroundActions, TERMINAL
                    manager = BackgroundActions(self.root)
                    task_path = manager.directory / state.waiting_task_id / 'task.json'
                    if task_path.exists() and manager.inspect(state.waiting_task_id)['status'] not in TERMINAL:
                        # No flow writes before acquiring its claim: another
                        # worker may already be collecting the terminal result.
                        self._release_claim()
                        continue
                return job
            return None
        scheduler = self.root / "state/instance_scheduler.json"
        if scheduler.is_file():
            try:
                active = set(json.loads(scheduler.read_text(encoding="utf-8")).get("active_slots") or [])
                if self.instance_id not in active:
                    return None
            except (OSError, TypeError, ValueError):
                return None
        rows: list[JobRecord] = []
        for job, path in self._queue_jobs():
            if (job and job.assigned_instance == self.instance_id
                    and job.status in {"queued", "dispatched", "running"} and job.flow_id):
                rows.append(job)
        rows.sort(key=lambda value: (
            1 if _is_placeholder_job(value) else 0, value.created_at))
        for job in rows:
            # Instance-bound workers use the same authoritative DB lease as
            # shared workers.  Returning an unclaimed row made the first
            # checkpoint fail with "checkpoint requires an owned lease".
            if getattr(self, "_db_lease_job_id", None) == job.job_id:
                return job
            if self._try_acquire_lock(job.job_id):
                self._lock_held = job.job_id
                return job
        return None

    def _publish_lifecycle(self, *, job, ctx, flow_state, phase, **facts):
        """Run the audited compose -> critic -> delivery Event pipeline.

        Notifications are an observability projection and fail open: a broken
        user channel is recorded in its own Event without changing the domain
        Event's result.

        Since the two-layer engine, ALL user-facing progress reporting has
        moved to the OUTER monitor loop (partner.runtime.supervisor +
        monitor_compose, LLM-generated messages).  The inner worker no longer
        publishes lifecycle notifications by default.  Set
        ``PARTNER_INNER_MESSAGING=1`` to restore the legacy inner publishing
        (diagnostics only).
        """
        import os as _os
        if _os.getenv("PARTNER_INNER_MESSAGING", "0") != "1":
            return {"ok": True, "suppressed": "inner_messaging_off",
                    "phase": phase, "reason": "inner lifecycle messages moved to outer monitor loop"}
        try:
            from partner.runtime.lifecycle_notifications import publish_lifecycle
            return publish_lifecycle(
                workspace=self.root, ctx=ctx, lifecycle_phase=phase,
                root_event_id=flow_state.root_event_id,
                flow_name=flow_state.flow_type, flow_type=flow_state.flow_type,
                intent_contract=job.intent_contract,
                is_child_flow=bool(job.suspended_flows), **facts)
        except Exception as exc:  # noqa: BLE001
            logger.warning("lifecycle notification failed for %s/%s: %s",
                           flow_state.flow_id, facts.get("node_id", ""), exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _apply_control(self, job: JobRecord, state: Any) -> bool:
        path = self.root / "state/application/controls" / f"{job.job_id}.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return False
        action = str(value.get("action") or "")
        if action not in {"pause", "cancel"}:
            return False
        if state.waiting_task_id:
            from partner.runtime.background_actions import BackgroundActions
            BackgroundActions(self.root).cancel(state.waiting_task_id)
        state.status = "paused" if action == "pause" else "cancelled"
        if action == "cancel":
            state.ready_node_ids = []
        self.store.save(state)
        job.status = state.status
        job.current_event_id = ""
        self._save_job(job)
        path.unlink(missing_ok=True)
        return True

    async def run_job_checkpoint(self, job: JobRecord) -> bool:
        # (2026-10-25) 取消信号硬闸：job 已请求取消时，不再推进任何事件——
        # 立即终态化 flow 并停止。此前 worker 从不检查 cancel_requested，
        # 已持有锁的 job 在取消后仍把 flow 跑完并继续发消息（幽灵 flow
        # 反复"收到/进展"刷屏的根因之一）。
        if getattr(job, "cancel_requested", 0):
            try:
                state = self.store.load(job.flow_id)
                if state.status not in {"completed", "failed", "cancelled"}:
                    state.status = "cancelled"
                    ctx = dict(state.run_context or {})
                    ctx["cancelled_by_request"] = True
                    state.run_context = ctx
                    self.store.save(state)
            except Exception:
                pass
            job.status = "cancelled"
            job.error = str(job.error or "cancelled by user request")
            self._save_job(job)
            return True
        state = self.store.load(job.flow_id)
        if (not state.current_event_id or state.waiting_task_id) and self._apply_control(job, state):
            return True
        if state.status == 'paused':
            return False
        from partner.runtime.request_budget import expired
        if (job.flow_type in {'project_iteration','new_project'}
                and expired(job.intent_contract) and not state.waiting_task_id):
            state.status = 'paused'
            self.store.save(state)
            job.status = 'paused'
            job.error = '本次观察时段结束，停止新增业务动作；目标是否达成以已有证据为准。'
            self._save_job(job)
            # 单入口设计：预算耗尽只收尾，不再自动启动 PDF 报告 job；
            # 只有请求显式要求 PDF（report_pdf / mode=report）时才补报告。
            if self._explicit_pdf_requested(job):
                self._maybe_start_report(job)
            return True
        try:
            definition = self.flows.get(state.flow_type, version=state.definition_version)
        except KeyError:
            job.status = "failed"
            job.error = "pinned_flow_definition_unavailable_after_restart"
            self._save_job(job)
            return True
        if state.catalog_version != self.catalog.version:
            # (2026-10-19) 重启/改代码后新提交的 job 常因 catalog 版本基线
            # 跨进程/时序漂移被 pin 检查误杀（pinned_catalog_unavailable_
            # after_restart），即使 builtin 事件集合完全一致。事件 handler 是
            # 运行时按名从当前 catalog 解析的，执行新定义对 job 安全；pin 的
            # 本意是防运行中定义漂移，但误杀重启场景的代价更大。因此统一
            # 改为 rebaseline 并继续，仅记 warning 供追溯。
            logger.warning("catalog drift for %s: %s -> %s; rebaseline and continue",
                           job.job_id, state.catalog_version, self.catalog.version)
            state.catalog_version = self.catalog.version
            state.builtin_catalog_version = self.catalog.builtin_version
            self.store.save(state)
        if state.definition_version != definition.version:
            job.status = "failed"
            job.error = "pinned_flow_definition_unavailable_after_restart"
            self._save_job(job)
            return True
        # Frontend routing is provisional. The actual three-pass intent Event
        # selects answer versus tool work before either suffix can start.
        if (state.flow_type in {'direct_answer', 'project_iteration', 'new_project'}
                and set(state.completed_node_ids) == {'understand_1', 'understand_2', 'understand_3'}
                and not state.current_event_id and not state.definition_history):
            intent = state.node_outputs.get('understand_3', {}).get('semantic_output') or {}
            target_name = intent.get('route')
            if state.flow_type == 'new_project' and target_name == 'project_iteration':
                target_name = 'new_project'  # Materialize through its init Event first.
            if target_name in {'direct_answer', 'project_iteration'} and target_name != state.flow_type:
                definition = self.flows.get(target_name)
                self.controller.route_after_intent(state,
                    self.flows.get(state.flow_type, version=state.definition_version), definition)
        if job.flow_type != state.flow_type:
            job.flow_type = state.flow_type
            self._save_job(job)
        constraints = ((job.intent_contract or {}).get('execution_constraints') or {})
        hard_deadline = float(constraints.get('run_until_epoch') or 0)
        if not hard_deadline and constraints.get('run_duration_seconds'):
            try:
                from datetime import datetime
                hard_deadline = (datetime.fromisoformat(str(job.created_at).replace('Z', '+00:00')).timestamp()
                                 + int(constraints['run_duration_seconds']))
            except (TypeError, ValueError, AttributeError):
                hard_deadline = 0
        if (hard_deadline and time.time() >= hard_deadline
                and state.status not in {'completed', 'failed', 'cancelled'}
                and not state.current_event_id):
            state.status = 'cancelled'
            state.run_context['deadline_exceeded'] = True
            state.run_context['hard_deadline_epoch'] = hard_deadline
            self.store.save(state)
            job.error = 'hard run deadline reached before complete finalization'
        if state.status in {"completed", "failed", "cancelled"}:
            if job.suspended_flows:
                suspended = dict(job.suspended_flows.pop())
                parent = self.store.load(str(suspended["parent_flow_id"]))
                if suspended.get('kind') == 'cycle':
                    from partner.runtime.cycle_children import merge_child
                    merge_child(self, parent, state, suspended)
                if suspended.get('kind')=='domain_handoff':
                    from partner.runtime.domain_handoff import merge_video_result
                    merge_video_result(parent,state)
                if suspended.get('kind') == 'benchmark':
                    from partner.runtime.benchmark_children import merge_child
                    merge_child(self, parent, state, suspended)
                try:
                    self.controller.resume(parent, child_flow_id=state.flow_id)
                except ValueError:
                    # The parent no longer references this child in its
                    # suspended list.  If the parent already reached a
                    # terminal state, the business work is done — reflect
                    # that instead of failing the whole job on a bookkeeping
                    # mismatch.  Otherwise the state is genuinely corrupt.
                    if parent.status in {"completed", "failed", "cancelled"}:
                        job.status = parent.status
                        job.flow_id = parent.flow_id
                        job.flow_type = parent.flow_type
                        job.ready_event_ids = []
                        job.completed_event_ids = list(parent.completed_node_ids)
                        if parent.status == "failed":
                            job.error = "event_flow_failed:" + ",".join(parent.failed_node_ids)
                        self._save_job(job)
                        return True
                    raise
                job.flow_id = parent.flow_id
                job.flow_type = parent.flow_type
                job.benchmark_arm_id = str(parent.run_context.get("benchmark_arm_id") or "")
                job.status = "running"
                # The child failure remains in its sealed Flow record.  Once
                # the parent has resumed and selected a recovery route it is
                # no longer the Job's current error.
                job.error = ""
                job.ready_event_ids = list(parent.ready_node_ids)
                self._save_job(job)
                return True
            job.status = state.status
            job.current_event_id = ""
            job.ready_event_ids = []
            job.completed_event_ids = list(state.completed_node_ids)
            if state.status == "failed":
                job.error = "event_flow_failed:" + ",".join(state.failed_node_ids)
            self._save_job(job)
            return True
        # Crash recovery happens before normal scheduling.  A terminal Summary
        # proves the node finished and is projected back into Flow state.  An
        # interrupted non-idempotent Event is never replayed automatically,
        # because its external side effect may already have happened.
        if state.current_event_id and not state.waiting_task_id and 'execute' in state.ready_node_ids:
            key = f"{job.job_id}:{state.flow_id}:execute"
            task_id = 'action_' + hashlib.sha256(key.encode()).hexdigest()[:24]
            receipt = self.root / 'state/event_runtime/background' / task_id / 'task.json'
            if receipt.exists():
                state.waiting_task_id = task_id
                self.store.save(state)
        # Background-task terminal consumption: the execute Event submitted an
        # async action; when its task reaches a terminal state, project the real
        # result back into Flow state and complete the node. Without this
        # closure a finished action would leave the job waiting on execute
        # forever, so the user never sees the outcome.
        if state.current_event_id and state.waiting_task_id:
            if not str(state.waiting_task_id).startswith("action_"):
                # Event-level async wait (e.g. cycle.delivery_settle's
                # "delivery_ack:<node>" — waiting for the delivery receipt
                # file).  This is NOT a BackgroundActions task: its directory
                # does not exist, and BackgroundActions.inspect() would crash
                # on the missing .state.lock.  Clear the wait so the event is
                # re-run idempotently on the next checkpoint, where it re-reads
                # the channel receipt file and either completes or keeps
                # waiting (its own deadline governs).
                state.waiting_task_id = ""
                self.store.save(state)
                return True
            from partner.runtime.background_actions import BackgroundActions, TERMINAL
            bm = BackgroundActions(self.root)
            # The background task directory can be gone (historical action_*
            # dirs have no retention policy): inspect() would crash on the
            # missing .state.lock.  Clear the wait so the execute Event is
            # re-run idempotently instead of checkpoint_crashed-ing the job.
            if not (bm.directory / state.waiting_task_id).is_dir():
                state.waiting_task_id = ""
                self.store.save(state)
                return True
            task_state = bm.inspect(state.waiting_task_id)
            if task_state.get("status") in TERMINAL:
                ev_id = state.current_event_id
                ev = self.ledger.get_event_history(ev_id)
                node_id = str((ev or {}).get("node_id") or "")
                folder = bm.directory / state.waiting_task_id
                result: dict[str, Any] = {}
                rp = folder / "result.json"
                if rp.is_file():
                    try:
                        result = json.loads(rp.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        result = {}
                if not result:
                    result = {"ok": task_state.get("status") == "completed",
                              "status": task_state.get("status"),
                              "error": task_state.get("error", "")}
                if not node_id:
                    # Unknown node identity: clear the wait so recovery does not
                    # get stuck, then let normal scheduling take over.
                    state.waiting_task_id = ""
                    self.store.save(state)
                else:
                    ok = bool(result.get("ok", task_state.get("status") == "completed"))
                    # Sentinel guard (2026-10-19): an internal placeholder
                    # (__PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE__) means the
                    # background action produced NO real result — the underlying
                    # LLM/bridge was busy or unavailable and the executor fell
                    # back to the placeholder.  Settling it as "completed" is the
                    # classic 0-evidence idle round.  Force it to failed so the
                    # job reports honestly and can retry.
                    _outcome = str(result.get("outcome") or result.get("summary") or "")
                    if ok and ("STILL_RUNNING" in _outcome or "unavailable" in _outcome.lower()):
                        ok = False
                        result["ok"] = False
                        result.setdefault("error", "后台动作未返回真实执行结果（内部占位符：agent 未实际执行），本轮视为执行失败")
                    # F2（单步前瞻，#218）：后台动作终态由本消费路径直接投影结果并完成
                    # 节点，action_execute 内的 resolve 只在事件被重跑时触发——异步路径不
                    # 重跑事件，故账本永远 pending（#216 实机断链）。在同链路 resolve。
                    try:
                        from partner.kernel.ports import resolve_foresight as _sf_resolve_w
                        _sfr = _sf_resolve_w(
                            str(self.root), str(state.waiting_task_id),
                            str(result.get("outcome") or result.get("summary") or "")[:300],
                            [str(x) for x in (result.get("evidence_refs") or [])],
                            success=ok)
                        if _sfr.get("matched") is False:
                            _sem = result.get("semantic_output")
                            if not isinstance(_sem, dict):
                                _sem = {}
                                result["semantic_output"] = _sem
                            _sem["single_step_foresight"] = {
                                "matched": False,
                                "deviation": _sfr.get("deviation", ""),
                                "lesson": _sfr.get("lesson", ""),
                            }
                    except Exception:
                        pass
                    terminal_status = "completed" if ok else "failed"
                    artifacts = [{"path": str(x), "kind": "artifact"}
                                 for x in (result.get("files") or [])]
                    summary = EventSummary(
                        event_id=ev_id, status=terminal_status,
                        headline=str(result.get("summary") or result.get("error")
                                     or "execute finished")[:500],
                        outcome=str(result.get("outcome") or result.get("summary") or "")[:2000],
                        semantic_output=(result if isinstance(result, dict) else {}),
                        notification_kind="routine",
                        evidence_refs=[str(x) for x in (result.get("evidence_refs") or [])],
                        artifacts=artifacts,
                        finished_at=task_state.get("finished_at", ""),
                        output_hash=hashlib.sha256(json.dumps(
                            result, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest(),
                    )
                    self.ledger.complete(ev_id, summary)
                    projected = {"ok": ok, "status": terminal_status,
                                 "summary": summary.headline,
                                 "semantic_output": result,
                                 "evidence_refs": summary.evidence_refs,
                                 "files": [a["path"] for a in artifacts]}
                    # Lift key result fields to the top level so downstream
                    # verify/reflect nodes read them exactly like a sync output.
                    if isinstance(result, dict):
                        for key, value in result.items():
                            projected.setdefault(key, value)
                    state.node_outputs[node_id] = projected
                    self.controller.mark_terminal(
                        state, definition, node_id, event_id=ev_id, summary=summary.to_dict())
                    state.waiting_task_id = ""
                    state.current_event_id = ""
                    self.store.save(state)
                    return True
        if state.current_event_id and not state.waiting_task_id:
            event_id = state.current_event_id
            summary = next((row for row in self.ledger.recent_summaries(
                limit=10000, include_audit=True) if row.get("event_id") == event_id), None)
            event = self.ledger.get_event_history(event_id)
            node_id = str(event.get("node_id") or "")
            if summary and node_id in state.ready_node_ids:
                semantic = summary.get("semantic_output") or {}
                projected = {
                    "ok": summary.get("status") == "completed",
                    "status": summary.get("status"), "summary": summary.get("headline"),
                    "semantic_output": semantic,
                    "evidence_refs": summary.get("evidence_refs") or [],
                    "files": [x.get("path") for x in summary.get("artifacts") or [] if isinstance(x, dict)],
                }
                # 把 semantic_output 里的关键字段（queued/delivered/receipt/message）
                # 提升回顶层，保持和正常 output 一致——否则下游 verify 读不到 queued。
                if isinstance(semantic, dict):
                    for key, value in semantic.items():
                        projected.setdefault(key, value)
                state.node_outputs[node_id] = projected
                self.controller.mark_terminal(
                    state, definition, node_id, event_id=event_id, summary=summary)
                state.current_event_id = ""; self.store.save(state)
                return True
            if node_id in state.ready_node_ids:
                node = definition.node(node_id); spec = self.catalog.get(node.event_type)
                if spec is not None and not spec.idempotent:
                    blocked = EventSummary(
                        event_id=event_id, status="blocked",
                        headline="非幂等 Event 在进程中断后需要核验",
                        outcome="运行时没有重放可能已发生的外部副作用。",
                        failure_class="runtime", mechanism="recovery/non_idempotent_unknown",
                        requires_human=True, notification_kind="blocker",
                    )
                    self.ledger.complete(event_id, blocked)
                    self.controller.mark_terminal(
                        state, definition, node_id, event_id=event_id,
                        summary=blocked.to_dict())
                    state.current_event_id = ""; self.store.save(state)
                    return True
            if event and not summary:
                self.ledger.complete(event_id, EventSummary(
                    event_id=event_id, status="cancelled", headline="进程中断，幂等步骤将重新执行",
                    failure_class="runtime", mechanism="recovery/interrupted_idempotent"))
            state.current_event_id = ""; self.store.save(state)
        if not state.ready_node_ids:
            return False
        node_id = state.ready_node_ids[0]
        job.status = "running"
        job.current_event_id = node_id
        self._save_job(job)
        self.adapter.task_id = job.job_id
        self.adapter.project_id = job.project_id
        self.adapter.event_type = definition.node(node_id).event_type
        self.adapter.instance_id = job.assigned_instance or job.origin_instance or self.instance_id
        ctx = EventContext(
            workspace=str(self.root), instance_workspace=str(self.root / 'instances' / (job.assigned_instance or job.origin_instance or self.instance_id)),
            instance_id=job.assigned_instance or job.origin_instance or self.instance_id, project_id=job.project_id,
            job_id=job.job_id, channel=job.channel, sender_id=job.sender_id,
            intake_instance_id=str(getattr(job, "intake_instance_id", "") or ""),
            adapter=self.adapter,
        )
        constraints = ((job.intent_contract or {}).get("execution_constraints") or {})
        ctx.job_deadline_epoch = float(constraints.get("run_until_epoch") or 0)
        if not ctx.job_deadline_epoch and constraints.get("run_duration_seconds"):
            try:
                from datetime import datetime
                created_epoch = datetime.fromisoformat(str(job.created_at).replace("Z", "+00:00")).timestamp()
                ctx.job_deadline_epoch = created_epoch + int(constraints["run_duration_seconds"])
            except (TypeError, ValueError, AttributeError):
                pass
        initial = {
            "request": job.request, "channel": job.channel,
            "sender_id": job.sender_id, "origin_instance": job.origin_instance,
            "project_id": job.project_id, "instance_id": ctx.instance_id,
            "job_id": job.job_id, "root_event_id":job.root_event_id, "report_policy": job.report_policy,
            "intent_contract": job.intent_contract,
            "attachments": job.attachments,
        }
        if job.suspended_flows:
            initial.update(dict(job.suspended_flows[-1].get("context") or {}))
        # The system under test receives only the protocol's public arm view.
        # Hidden evaluator labels and expected outputs remain in the parent.
        if (state.run_context.get("run_mode") == "benchmark"
                and state.flow_type not in {"benchmark_experiment", "v4_benchmark_suite",
                                            "v5_research_study"}):
            public = initial.get("benchmark_subject_view")
            initial["intent_contract"] = {
                "original_request": job.request,
                "mode": "benchmark_subject", "scope": "isolated_subject",
                "benchmark_subject_view": dict(public) if isinstance(public, dict) else {},
                "execution_constraints": {},
            }
        if state.flow_type == 'project_cycle':
            from partner.kernel.ports import runtime_cycle_enrich as enrich
            initial = enrich(ctx, initial, state.node_outputs)
        from partner.runtime.wait_notifications import dispatch_if_due
        await dispatch_if_due(self,job,state,ctx)
        # Announce every newly entered Flow once, including dynamically
        # inserted active-learning, benchmark, report and evolution children.
        if not state.run_context.get("lifecycle_flow_started"):
            descriptions = []
            for flow_node in definition.nodes:
                event_def = self.catalog.get(flow_node.event_type)
                descriptions.append(event_def.description if event_def else flow_node.event_type)
            if not state.run_context.get("lifecycle_plan_announced"):
                await asyncio.to_thread(
                    self._publish_lifecycle, job=job, ctx=ctx, flow_state=state,
                    phase="flow_planned", planned_events=descriptions)
                state.run_context["lifecycle_plan_announced"] = True
            await asyncio.to_thread(
                self._publish_lifecycle, job=job, ctx=ctx, flow_state=state,
                phase="flow_started")
            state.run_context["lifecycle_flow_started"] = True
            self.store.save(state)
        node_spec = definition.node(node_id)
        event_def = self.catalog.get(node_spec.event_type)
        event_index = next((i for i, item in enumerate(definition.nodes, 1)
                            if item.node_id == node_id), 0)
        lifecycle_facts = {
            "node_id": node_id, "event_type": node_spec.event_type,
            "event_description": event_def.description if event_def else node_spec.event_type,
            "event_index": event_index, "event_total": len(definition.nodes),
        }
        lifecycle_key = f"{state.flow_id}:{node_id}"
        if state.run_context.get("lifecycle_active_event") != lifecycle_key:
            await asyncio.to_thread(
                self._publish_lifecycle, job=job, ctx=ctx, flow_state=state,
                phase="event_started", **lifecycle_facts)
            state.run_context["lifecycle_active_event"] = lifecycle_key
            state.run_context.pop("lifecycle_waiting_event", None)
            self.store.save(state)
        pending=asyncio.create_task(self.runner.run_ready_node(state,definition,node_id,ctx,initial))
        # 节点级看门狗（修复④）：单个 Event 最久允许 event_timeout + 60s 宽限。
        # 复盘实锤：01/02/03 的 LLM 节点（message_critic/plan_propose）running 后
        # 5 小时无 finished，直到 job 级 stale sweep 才标记 failed，期间零产出。
        # to_thread 的线程无法被 wait_for 真正取消，若 Hermes 子进程卡死会占满
        # 线程池导致 worker 整体挂起——这里保证 worker 到点强制推进，绝不无限等。
        # (2026-10-18) 与 runner.py 放大逻辑保持一致：ollama LLM 事件原始超时
        # 300s→900s，若看门狗仍按 300+60=360s 计算，judge 等慢 LLM 节点会在
        # 6 分钟就被强制判失败（实测 NameError 崩溃点触发即此类）。
        _event_timeout = int(event_def.timeout_seconds) if event_def else 300
        # (2026-10-19) 与 runner.py 同源修复：ollama 检测不再依赖 backend 名
        # （实际是 hermes/direct），LLM 事件无条件放大；深度节点以
        # PARTNER_OLLAMA_DEEP_TIMEOUT_SEC=1500 为准。
        if getattr(event_def, 'execution_method', '') == 'llm':
            # (2026-10-28 提速) 与 runner.py 同源：qwen 云 API 深度节点
            # 60-120s 完成，DEEP 默认 300s（本地 ollama 可经 env 显式调大）。
            # 原 1500s 使看门狗 26 分钟才强切，属"停滞等待"主因。
            try:
                _deep_env = int(float(os.environ.get("PARTNER_OLLAMA_DEEP_TIMEOUT_SEC", "300")))
            except Exception:
                _deep_env = 300
            _event_timeout = max(_event_timeout, _deep_env)
        watchdog = max(60, _event_timeout + 60)
        watch_started = time.time()
        watch_fired = False
        while not pending.done():
            try:
                done, _ = await asyncio.wait({pending}, timeout=30)
                if done:
                    break
                await dispatch_if_due(self, job, state, ctx)
                if time.time() - watch_started > watchdog:
                    pending.cancel()
                    try:
                        await pending
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001
                        pass
                    result = EventRunResult(state, node_id, "", {
                        "ok": False, "status": "failed",
                        "error": f"节点执行超过 {watchdog}s 仍未完成，按失败推进以避免 worker 挂起",
                        "failure_class": "runtime",
                        "mechanism": "node_watchdog_timeout",
                        "semantic_output": {
                            "node_id": node_id, "event_type": node_spec.event_type,
                            "watchdog_seconds": watchdog,
                            "reason": "node_watchdog_timeout",
                        },
                    })
                    watch_fired = True
                    break
            except asyncio.CancelledError:
                raise
        if not watch_fired:
            result = await pending
        next_description = ""
        for next_node_id in result.flow_state.ready_node_ids[:1]:
            try:
                next_spec = definition.node(next_node_id)
                next_event = self.catalog.get(next_spec.event_type)
                next_description = (next_event.description if next_event else next_spec.event_type)
            except (KeyError, AttributeError):
                pass
        if result.output.get("status") == "waiting":
            if (result.output.get("first_wait", True)
                    and result.flow_state.run_context.get("lifecycle_waiting_event") != lifecycle_key):
                await asyncio.to_thread(
                    self._publish_lifecycle, job=job, ctx=ctx, flow_state=result.flow_state,
                    phase="event_waiting", event_summary=result.output.get("summary")
                    or result.output.get("error"), next_event_description=next_description,
                    **lifecycle_facts)
                result.flow_state.run_context["lifecycle_waiting_event"] = lifecycle_key
                self.store.save(result.flow_state)
            self._save_job(job)
            return False
        await asyncio.to_thread(
            self._publish_lifecycle, job=job, ctx=ctx, flow_state=result.flow_state,
            phase="event_completed" if result.output.get("ok") else "event_failed",
            event_summary=result.output.get("summary") or result.output.get("error"),
            next_event_description=next_description,
            **lifecycle_facts)
        result.flow_state.run_context.pop("lifecycle_active_event", None)
        result.flow_state.run_context.pop("lifecycle_waiting_event", None)
        self.store.save(result.flow_state)
        if result.flow_state.status in {"completed", "failed", "cancelled"}:
            milestone_facts = {}
            if result.flow_state.flow_type == 'project_cycle_round':
                flow_outputs=result.flow_state.node_outputs
                design=((flow_outputs.get('design') or {}).get('semantic_output') or {})
                execute=(flow_outputs.get('execute') or {})
                verify=((flow_outputs.get('verify') or {}).get('semantic_output') or {})
                reflect=((flow_outputs.get('reflect') or {}).get('semantic_output') or {})
                guard=((flow_outputs.get('budget_guard') or {}).get('semantic_output') or {})
                milestone_facts={'round_number':guard.get('round_number') or design.get('round_number'),
                    'hypothesis':design.get('hypothesis'),'round_goal':design.get('round_goal'),
                    'verified':verify.get('verified'),'route':guard.get('route'),
                    'execution_status':execute.get('status'),
                    'execution_summary':execute.get('summary'),
                    'execution_error':execute.get('error'),
                    'artifacts':[row.get('path') for row in verify.get('evidence') or []
                                 if isinstance(row,dict) and row.get('valid')][:3],
                    'finding':reflect.get('lesson') or reflect.get('result'),
                    'information_gain':guard.get('information_gain'),
                    'reason':guard.get('reason'),'next_hypothesis':guard.get('next_hypothesis'),
                    'next_round_goal':guard.get('next_round_goal'),
                    'guard_reasons':guard.get('guard_reasons') or []}
            elif result.flow_state.flow_type == 'active_learning':
                handoff=((result.flow_state.node_outputs.get('handoff') or {}).get('semantic_output') or {})
                milestone_facts={'learning_status':handoff.get('status'),
                    'source_urls':handoff.get('source_urls') or [],
                    'source_ideas':handoff.get('source_ideas') or [],
                    'required_next_evidence':handoff.get('required_next_evidence')}
            else:
                # Generic flow completion: collect the real artifacts and the
                # last substantive summary so the wrap-up message states facts
                # (PDF produced, report sent) instead of an empty "flow done"
                # line that the LLM publish gate may then mis-infer from.
                outputs = result.flow_state.node_outputs or {}
                pdfs = []
                for node_out in outputs.values():
                    if not isinstance(node_out, dict):
                        continue
                    files = node_out.get('files') or []
                    for row in files:
                        if isinstance(row, dict):
                            row = row.get('path') or row.get('file') or ''
                        if str(row).lower().endswith('.pdf'):
                            pdfs.append(str(row))
                    p = node_out.get('pdf_path')
                    if p and str(p).lower().endswith('.pdf') and str(p) not in pdfs:
                        pdfs.append(str(p))
                synth = ((outputs.get('synthesize') or {}).get('semantic_output') or {})
                report = ((outputs.get('report_pdf') or {}).get('semantic_output') or {})
                summary = synth.get('summary') or synth.get('result') or report.get('summary') or ''
                milestone_facts = {'artifacts': pdfs[:3], 'finding': summary}
            await asyncio.to_thread(
                self._publish_lifecycle, job=job, ctx=ctx, flow_state=result.flow_state,
                phase="flow_completed" if result.flow_state.status == "completed" else "flow_failed",
                event_summary=((str(result.output.get("summary") or "当前流程").rstrip("。") + "；全部 Event 已完成")
                               if result.flow_state.status == "completed"
                               else str(result.output.get("error") or result.flow_state.status)),
                milestone_facts=milestone_facts)
        if self._apply_control(job, result.flow_state):
            return True
        if node_id == 'init' and result.output.get('ok'):
            project_id = result.output.get('project_id')
            if project_id:
                job.project_id = result.flow_state.project_id = str(project_id)
                self.store.save(result.flow_state)
        if (node_id in {'understand_3', 'init'} and result.output.get('ok')
                and job.channel and job.sender_id and job.project_id):
            from partner.kernel import ports as _ports
            if _ports.project_registry(self.root).get_brief_summary(job.project_id):
                origin = job.intake_instance_id or job.origin_instance or job.persona_hint
                _ports.session_context(self.root).bind(
                    f'{job.channel}:{origin}:{job.sender_id}', job.project_id)
        job.current_event_id = ""
        job.ready_event_ids = list(result.flow_state.ready_node_ids)
        job.completed_event_ids = list(result.flow_state.completed_node_ids)
        job.status = result.flow_state.status if result.flow_state.status != "running" else "running"
        # A child branch may finish either successfully or honestly failed.
        # Keep the owning Job schedulable for the next checkpoint, where the
        # parent is resumed and can report the child outcome.
        if result.flow_state.status in {"completed", "failed", "cancelled"} and job.suspended_flows:
            job.status = "running"
            if result.flow_state.status != "running":
                # Parent recovery owns the next state; do not expose a stale
                # child error as the status of a running Job.
                job.error = ""
        if result.flow_state.status == "failed" and not job.suspended_flows:
            job.error = str(result.output.get("error") or "event_flow_failed")
        elif result.flow_state.status == "completed" and not job.suspended_flows:
            # A historical failure that the flow later recovered from must not
            # leave status=completed + error=event_flow_failed.  Clear the stale
            # error so the authoritative terminal state is self-consistent.
            job.error = ""
        # (2026-10-28 方向 #7) 轨迹沉淀：每个 flow 收尾时被动采集
        # (plan, execute, verify) 三元组到 state/event_runtime/trajectories/，
        # 作为自训前瞻世界模型的训练集。旁路记录，绝不阻塞收尾。
        if result.flow_state.status in {"completed", "failed", "cancelled"}:
            try:
                from partner.runtime.trajectory import collect_round_triplet
                collect_round_triplet(
                    workspace=self.root, job_id=job.job_id, project_id=job.project_id,
                    flow_id=result.flow_state.flow_id, flow_type=result.flow_state.flow_type,
                    flow_status=result.flow_state.status,
                    node_outputs=result.flow_state.node_outputs,
                    request=str(job.request or (job.intent_contract or {}).get('original_request') or ''))
            except Exception:
                pass
        if node_id=='execute' and result.output.get('requested_child_flow') and not job.suspended_flows:
            from partner.runtime.domain_handoff import insert_video
            insert_video(self,job,result.flow_state,result.output['requested_child_flow'])
        # 单入口设计：route 只产出 continue / complete，不再按 route 值插入
        # active_learning / self_evolution 子 flow——补知识与机制改造由下一轮
        # cycle 的 plan / flow（source_retrieve、reflect_to_evolve 等）负责。
        cycle_child = result.output.get('cycle_child') or (
            result.output.get('semantic_output') or {}).get('cycle_child')
        if cycle_child:
            from partner.runtime.cycle_children import start_child
            output_for_child = dict(result.output)
            output_for_child['cycle_child'] = cycle_child
            start_child(self, job, result.flow_state, output_for_child)
        benchmark_child = result.output.get('benchmark_child') or (
            result.output.get('semantic_output') or {}).get('benchmark_child')
        if benchmark_child:
            from partner.runtime.benchmark_children import start_child
            start_child(self, job, result.flow_state, result.output)
        self._save_job(job)
        return True

    def _sweep_stale_jobs(self) -> bool:
        """Fail jobs that look hung so the queue never deadlocks.

        A running job whose job file has not been touched for
        ``STALE_JOB_SECONDS`` is presumed to have lost its worker (crash,
        network hang, orphaned lease).  Sweeping it to ``failed`` releases the
        queue slot.  Only shared-mode workers sweep (instance-bound workers
        own exactly their instance's jobs and the lease heartbeat is enough).
        """
        if not self.shared_mode:
            return False
        from datetime import datetime as _dt, timezone as _tz
        now = _dt.now(_tz.utc).timestamp()
        threshold = float(os.environ.get("PARTNER_STALE_JOB_SECONDS", "1800"))
        swept = False
        for job, path in self._queue_jobs():
            if not (job and job.status in {"queued", "dispatched", "running"}):
                continue
            updated = str(getattr(job, "updated_at", "") or "")
            try:
                updated_ts = _dt.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError):
                updated_ts = 0.0
            # Only sweep jobs older than the threshold and never a job we hold.
            if updated_ts and (now - updated_ts) > threshold:
                if self._lock_held == job.job_id:
                    continue
                try:
                    if not self._try_acquire_lock(job.job_id):
                        continue
                    self._lock_held = job.job_id
                    job.status = "failed"
                    # 2026-11-05: 同一个 "no worker update" 无法区分"根本没 worker"
                    # 与"flow 从未注册"与"lease 断了"。写入可行动的原因码。
                    try:
                        from partner.runtime.stall_attribution import attribute as _stall_attr
                        _names = getattr(self, "_flow_names_cache", None)
                        if _names is None:
                            try:
                                from partner.kernel.ports import flow_registry as _bfr
                                _names = self._flow_names_cache = set(_bfr(str(self.root)).names())
                            except Exception:  # noqa: BLE001
                                _names = set()
                        _reason = _stall_attr(job, names=_names, has_worker=True,
                                              threshold_s=threshold)
                    except Exception:  # noqa: BLE001
                        _reason = "stale_no_update"
                    job.error = "stale_job_swept:" + _reason + " for " + str(int(threshold)) + "s"
                    self._save_job(job)
                    logger.warning("stale job swept: %s (no update for %ss)", job.job_id, int(threshold))
                    swept = True
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    self._release_claim()
        return swept

    def _sweep_stale_flows(self) -> bool:
        """Reap ghost flows: a flow stuck ``running`` under a terminal job.

        (2026-10-26 问题84c) 双 flow 场景下（主 flow failed 后其 aspect/子
        flow 无人驱动），flow 会以 running 状态空转残留，job 已 terminal 但
        flow 文件长时间未更新。此类残留只产生状态错位，把 flow 标 failed
        并记录原因，不触碰 job 本体。
        """
        from datetime import datetime as _dt, timezone as _tz
        now = _dt.now(_tz.utc).timestamp()
        threshold = float(os.environ.get("PARTNER_STALE_FLOW_SECONDS", "1200"))
        reaped = False
        try:
            for flow_path in sorted(self.store.directory.glob("*.json")):
                try:
                    raw = json.loads(flow_path.read_text(encoding="utf-8-sig"))
                except Exception:  # noqa: BLE001
                    continue
                if raw.get("status") != "running":
                    continue
                updated = str(raw.get("updated_at") or "")
                try:
                    updated_ts = _dt.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
                except (ValueError, TypeError):
                    updated_ts = 0.0
                if not updated_ts or (now - updated_ts) <= threshold:
                    continue
                job_id = str(raw.get("task_id") or "")
                job_path = self.jobs_dir / f"{job_id}.json"
                job_terminal = False
                if job_path.is_file():
                    job = self._load_job(job_path)
                    job_terminal = bool(job and job.status in {"failed", "completed", "cancelled"})
                else:
                    # (2026-10-26 问题84c-2) job 文件缺失（cleanup/归档后）且
                    # flow 空转超阈值 → 孤儿 flow，直接回收，不再依赖 job 文件。
                    job_terminal = True
                if not job_terminal:
                    continue
                state = self.store.load(str(raw.get("flow_id") or flow_path.stem))
                state.status = "failed"
                state.error = "stale_flow_reaped: job terminal, flow not updated for %ss" % int(threshold)
                self.store.save(state)
                logger.warning("stale flow reaped: %s (job %s terminal, no update for %ss)",
                               state.flow_id, job_id, int(threshold))
                reaped = True
        except Exception:  # noqa: BLE001 - reaping is best-effort, never blocks the loop
            pass
        return reaped

    async def run_forever(self, poll_seconds: float = 1.0) -> None:
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGTERM", "SIGINT"):
                if hasattr(signal, name):
                    signal.signal(getattr(signal, name), self.stop)
        # (task graph step 3) Requeue task graphs whose worker lease expired.
        try:
            recovered = self._task_graph_bridge().recover()
            if recovered:
                logger.info("task graph: requeued %s task(s) after a lost lease", recovered)
        except Exception:
            logger.debug("task graph lease recovery skipped", exc_info=True)
        # (P3, 2026-12-09) Close graphs whose Job is already terminal: older
        # workers never mirrored terminal states, so the task view could show
        # tasks stuck in "running" forever.
        try:
            self._repair_terminal_task_graphs()
        except Exception:
            logger.debug("task graph startup repair skipped", exc_info=True)
        last_flow_sweep = 0.0
        while not self._stopping:
            # Engine control gate: honour stop/pause before pulling work.
            blocker = await asyncio.to_thread(self._control_blocker)
            if blocker:
                await asyncio.sleep(poll_seconds)
                continue
            # (2026-10-26 问题84c) 幽灵 flow 回收：job 已 terminal（failed/
            # completed）或其下仍有 flow 空转 running（如 aspect 子 flow 未被
            # 驱动、双 flow 状态错位）→ 标 failed，防止面板状态错位与续轮误读。
            # 注意：必须放在 stale-job sweep 之前——历史残留 job 会让
            # _sweep_stale_jobs 每轮返回 True，把 flow 回收永久短路（84j 实证：
            # 两个空转 flow 超 20 分钟未被回收）。
            stale_flow = False
            now_mono = time.monotonic()
            flow_sweep_interval = float(os.environ.get("PARTNER_FLOW_SWEEP_SECONDS", "15"))
            if now_mono - last_flow_sweep >= flow_sweep_interval:
                last_flow_sweep = now_mono
                stale_flow = await asyncio.to_thread(self._sweep_stale_flows)
            if stale_flow:
                await asyncio.sleep(poll_seconds)
                continue
            # Stale-job sweeper: a running job whose file has not been updated
            # for STALE_JOB_SECONDS is treated as hung (worker died mid-run,
            # network hang, no heartbeat).  Mark it failed so it stops blocking
            # the queue in front of real user tasks.
            stale = await asyncio.to_thread(self._sweep_stale_jobs)
            if stale:
                await asyncio.sleep(poll_seconds)
                continue
            # A slow filesystem must not block the asyncio control loop.
            # Await the single scan: never overlap claim attempts on this worker.
            if self.scheduler_mode:
                seeded = await asyncio.to_thread(self._seed_queued_jobs)
                if seeded:
                    logger.info("task graph: seeded %s queued Job(s)", seeded)
                job = await asyncio.to_thread(self._claim_scheduled_job)
            else:
                job = await asyncio.to_thread(self.next_job)
            if not job:
                await asyncio.sleep(poll_seconds)
                continue
            try:
                # Run the WHOLE job lifecycle under one atomic claim.  This
                # prevents other workers from re-entering the same flow and
                # re-running nodes (the previous one-checkpoint-per-claim
                # design let three workers alternate on one job and replay
                # execute/verify/send several times).
                await self._run_with_lease(job)
            finally:
                if self.scheduler_mode:
                    try:
                        self._finish_scheduled_job(job)
                    except Exception:  # noqa: BLE001
                        logger.debug("scheduler completion skipped", exc_info=True)
                self._release_claim()

    def _control_blocker(self, job: JobRecord | None = None) -> str | None:
        """Return 'stop'/'pause' when an unconsumed engine control applies.

        Controls are written by the instance's message thread on user
        instruction; they cross the process boundary to this worker.  When a
        job is given, controls for that job's instance are preferred, falling
        back to global controls (user-level stop/pause).
        """
        try:
            from partner.kernel import ports as _ports
            persona = ""
            if job is not None:
                persona = str(getattr(job, "assigned_instance", "") or getattr(job, "origin_instance", "") or "")
            _ports.active_controls(self.root, persona_hint=persona or None)
            if not controls and persona:
                _ports.active_controls(self.root)
        except Exception:  # noqa: BLE001
            return None
        for control in controls:
            kind = str(control.get("kind") or "")
            if kind in {"stop", "pause"}:
                return kind
        return None

    async def _run_with_lease(self, job):
        has_db_lease = bool(getattr(self, '_db_lease_owner', None))
        needs_heartbeat = has_db_lease or (
            self.scheduler_mode and self._scheduler_lease is not None
        )
        if not needs_heartbeat:
            return await self._run_job_to_terminal(job)
        stop = threading.Event()
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(self._run_job_to_terminal(job))
        def heartbeat():
            while not stop.wait(10):
                valid = True
                if has_db_lease:
                    try:
                        valid = self._renew_lease()
                    except Exception:
                        valid = False
                lease = self._scheduler_lease
                if valid and self.scheduler_mode and lease is not None:
                    try:
                        valid = self._task_scheduler().renew(lease)
                    except Exception:
                        valid = False
                if not valid:
                    self._lease_lost = True
                    loop.call_soon_threadsafe(task.cancel)
                    return
        thread = threading.Thread(target=heartbeat, daemon=True, name='partner-lease')
        thread.start()
        try:
            await task
        except asyncio.CancelledError:
            self._lease_lost = True
            self._stopping = True
            raise
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 35)
            if thread.is_alive():
                self._lease_lost = True
                self._stopping = True

    def _apply_entry_decision(self, job: JobRecord) -> bool:
        """Run the one-call entry decision for a web turn job.

        Returns True when the turn was answered directly (the job is completed
        here and the flow must not run).  For a bounded task the plan is written
        back into the intent contract (``precomputed_plan``) and the flow
        continues without another intent/plan model call.
        """
        contract = job.intent_contract if isinstance(job.intent_contract, dict) else {}
        if str(contract.get("entry") or "") != "turn":
            return False
        from partner.runtime.entry_decision import decide_turn
        try:
            decision = decide_turn(
                workspace=str(self.root),
                text=str(job.request or ""),
                messages=list(contract.get("recent_messages") or []),
                provider=str(contract.get("entry_provider") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the bounded flow
            logger.warning("entry decision failed for %s: %s", job.job_id, exc)
            decision = {"mode": "project_iteration", "reply": "", "plan": []}
        if str(decision.get("mode")) == "direct_answer" and str(decision.get("reply") or "").strip():
            from datetime import datetime, timezone
            job.status = "completed"
            job.finished_at = datetime.now(timezone.utc).isoformat()
            job.flow_type = "direct_answer"
            job.error = ""
            metadata = dict(job.metadata or {})
            metadata["turn_reply"] = str(decision.get("reply") or "")
            metadata["turn_mode"] = "direct_answer"
            job.metadata = metadata
            contract = dict(contract)
            contract["profile"] = "quick"
            _constraints = contract.get("execution_constraints")
            _constraints = dict(_constraints) if isinstance(_constraints, dict) else {}
            _constraints.setdefault("evolution_cycle", False)
            _constraints["profile"] = "quick"
            contract["execution_constraints"] = _constraints
            contract["entry_done"] = True
            job.intent_contract = contract
            try:
                self._save_job(job)
            except Exception:  # noqa: BLE001
                logger.debug("entry decision save skipped for %s", job.job_id, exc_info=True)
            try:
                self._write_terminal_trace(job)
            except Exception:  # noqa: BLE001
                logger.debug("entry terminal trace skipped for %s", job.job_id, exc_info=True)
            return True
        contract = dict(contract)
        contract.pop("entry", None)
        profile = str(decision.get("profile") or "").strip().lower()
        if profile not in ("quick", "deep"):
            profile = "deep"
        if str(getattr(job, "flow_type", "") or "") == "quick_action":
            # The short flow was chosen at submit time by the deterministic
            # classifier; the decision must not upgrade it to the deep profile.
            profile = "quick"
        contract["profile"] = profile
        contract["research_intent"] = bool(decision.get("research_intent"))
        _constraints = contract.get("execution_constraints")
        _constraints = dict(_constraints) if isinstance(_constraints, dict) else {}
        _constraints.setdefault("evolution_cycle", False)
        _constraints["profile"] = profile
        contract["execution_constraints"] = _constraints
        plan = [str(step).strip() for step in (decision.get("plan") or []) if str(step).strip()]
        if plan:
            contract["precomputed_plan"] = plan
        job.intent_contract = contract
        try:
            self._save_job(job)
        except Exception:  # noqa: BLE001
            logger.debug("entry plan save skipped for %s", job.job_id, exc_info=True)
        return False

    def _ensure_task_projection(self, job: JobRecord) -> int:
        """Compile the bound flow DAG (and the plan) into the task graph (P2).

        The Job stays the executor; the graph becomes a real multi-node DAG and
        is reconciled from the persisted EventFlowState after every checkpoint.
        """
        try:
            state = self.store.load(job.flow_id)
            definition = self.flows.get(
                state.flow_type, version=state.definition_version or "")
            flow_nodes = [
                {"node_id": node.node_id, "event_type": node.event_type,
                 "depends_on": list(node.depends_on)}
                for node in definition.nodes
            ]
            action_node = next(
                (node.node_id for node in definition.nodes
                 if node.event_type == "project.action_execute"), "")
            contract = job.intent_contract if isinstance(job.intent_contract, dict) else {}
            plan_steps = [str(step).strip()
                          for step in (contract.get("precomputed_plan") or [])
                          if str(step).strip()]
            return self._task_graph_bridge().ensure_flow_nodes(
                job, flow_nodes, plan_steps=plan_steps,
                action_node_id=action_node)
        except Exception:
            logger.debug("task projection skipped for %s", job.job_id, exc_info=True)
            return 0

    def _sync_task_projection(self, job: JobRecord) -> int:
        try:
            state = self.store.load(job.flow_id)
            return self._task_graph_bridge().sync_progress(job, state)
        except Exception:
            logger.debug("task projection sync skipped for %s", job.job_id, exc_info=True)
            return 0

    async def _run_job_to_terminal(self, job: JobRecord) -> None:
        """Drive one claimed job through checkpoints until it reaches a
        terminal state (completed/failed/cancelled) or produces no work.
        A crash marks the job failed instead of re-claiming in a loop."""
        try:
            self._task_graph_bridge().seed(job)
        except Exception:
            logger.debug("task graph seed skipped for %s", job.job_id, exc_info=True)
        if self._apply_entry_decision(job):
            return
        self._ensure_task_projection(job)
        for _ in range(500):  # generous safety cap against runaway loops
            if self._stopping:
                return  # A saved Event boundary is safe for graceful reload.
            # Engine: honour stop/pause at safe node boundaries.  The job is
            # paused (a recoverable state) so a later resume continues it.
            blocker = self._control_blocker(job)
            if blocker:
                job.status = "paused"
                job.error = f"engine_control:{blocker}"
                try:
                    self._save_job(job)
                except Exception:  # noqa: BLE001
                    pass
                return
            try:
                worked = await self.run_job_checkpoint(job)
            except Exception as exc:  # noqa: BLE001
                job.status = "failed"
                job.error = f"checkpoint_crashed: {type(exc).__name__}: {exc}"
                try:
                    self._save_job(job)
                    self._write_terminal_trace(job)
                except Exception:
                    pass
                return
            if worked:
                self._sync_task_projection(job)
            if not worked:
                # flow 已 terminal 时 checkpoint 常返回 False（无 ready 节点），
                # 但 job 可能已 failed/completed——仍必须走 cycle 出口判定，
                # 让 continue/complete 语义和终态 trace 正常落地。
                if job.status in {"completed", "failed", "cancelled"}:
                    try:
                        self._maybe_continue_iteration(job)
                    except Exception:
                        pass
                    # (2026-10-31 机制门升级 e2e) 回执投影是 best-effort 收尾副作用，
                    # 任何异常都不允许把 worker 主循环打死（实证：崩溃→进行中
                    # pdf_report flow 悬挂→stale reaper 收割→e2e 截断）。
                    try:
                        from partner.runtime.iteration_receipts import write_request_receipts
                        write_request_receipts(self.root, job.root_event_id)
                    except Exception:
                        pass
                    try:
                        self._write_terminal_trace(job)
                    except Exception:
                        pass
                return
            if job.status == 'paused':
                return
            if job.status in {"completed", "failed", "cancelled"}:
                try:
                    self._maybe_continue_iteration(job)
                except Exception:
                    pass
                try:
                    from partner.runtime.iteration_receipts import write_request_receipts
                    write_request_receipts(self.root, job.root_event_id)
                except Exception:
                    pass
                try:
                    self._write_terminal_trace(job)
                except Exception:
                    pass
                return

    def _maybe_start_report(self, job: JobRecord, *, supersedes_report: str = '',
                            revision_source: str = '', review_feedback: str = '',
                            reissue_source: str = '') -> str | None:
        """仅在显式要求 PDF 时调用：enqueue 一个 PDF_REPORT job
        （report_decide → draft → pdf_render）。

        单入口设计中 complete 只收尾、不自动出 PDF；调用方
        ``_maybe_continue_iteration`` 已用 ``_explicit_pdf_requested`` 把关
        （intent_contract.execution_constraints.report_pdf is True 或
        mode == "report"）。"""
        import uuid
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        try:
            flow = self.store.load(job.flow_id)
        except Exception:
            return
        # (2026-10-25, 问题83m) 幂等：同一 root_event 下已有 active pdf_report
        # job（queued/running/dispatched/pending）时不再重复创建——保证最终轮
        # 只产出一份 PDF，杜绝"PDF 乱序/重复投递"（手动重放曾创建两个同型 job）。
        try:
            from partner.kernel import storage as _storage
            for prev in _storage.related_jobs(self.root, job.root_event_id):
                if prev.get('flow_type') == 'pdf_report' and prev.get('status') in (
                        'queued', 'running', 'dispatched', 'pending'):
                    return None
        except Exception:
            pass
        # 显式要求 PDF 是硬条件：用户/调用方明确要报告时不被内部
        # report_decision / report_policy 否决；只有在非显式调用（历史
        # 路径）时才退回 report_decision / report_policy 兜底。
        explicit_pdf = self._explicit_pdf_requested(job)
        try:
            rd = (flow.node_outputs or {}).get('report_decision') or {}
            rd_sem = rd.get('semantic_output') if isinstance(rd.get('semantic_output'), dict) else None
        except Exception:
            rd_sem = None
        if not explicit_pdf:
            if rd_sem is not None:
                if rd_sem.get('report_requested') is not True:
                    return None
            elif job.report_policy == 'none':
                return None
        # 从已完成的 project_iteration flow 收集证据文件
        evidence = [str(a.get("path") if isinstance(a, dict) else a) for a in job.attachments]
        inherited_evidence = []
        evidence_ids = {}
        figure_manifest = ""
        if supersedes_report:
            prior_report = self._load_job(self.jobs_dir / f'{supersedes_report}.json')
            if prior_report:
                # Revision feedback is additional evidence, not a replacement
                # for sources supporting the already verified original text.
                prior_contract = prior_report.intent_contract or {}
                inherited_evidence = list(prior_contract.get('evidence_refs') or [])
                evidence.extend(inherited_evidence)
                try:
                    previous_outputs = self.store.load(prior_report.flow_id).node_outputs
                    previous_sources = previous_outputs.get('sources', {})
                    figure_manifest = previous_outputs.get('visuals',{}).get('manifest_path','')
                    if figure_manifest and Path(figure_manifest).is_file():
                        for asset in json.loads(Path(figure_manifest).read_text()).get('images',[]):
                            evidence.extend(r['path'] for r in asset['sources'])
                    evidence_ids = {row['path']:row['evidence_id'] for row in
                        previous_sources.get('semantic_output', {}).get('sources', [])}
                except (OSError, ValueError, KeyError):
                    pass
        try:
            for value in flow.node_outputs.values():
                if not isinstance(value, dict):
                    continue
                sem = value.get("semantic_output") if isinstance(value.get("semantic_output"), dict) else {}
                evidence.extend(str(x) for x in (
                    value.get("evidence_refs") or value.get("files")
                    or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        # 若该 job 下挂了子 flow（cycle / improvement 子任务），PDF 证据必须
        # 包含子 flow 的产物，否则报告只反映主 flow 的检索结果，与消息内容
        # （子 flow 的学习/改进结论）不一致。
        try:
            child_ids = [str(s.get('child_flow_id')) for s in (job.suspended_flows or [])
                         if s.get('child_flow_id')]
            for cid in child_ids:
                if not cid:
                    continue
                cf = self.store.load(cid)
                for value in (cf.node_outputs or {}).values():
                    if not isinstance(value, dict):
                        continue
                    sem = value.get("semantic_output") if isinstance(value.get("semantic_output"), dict) else {}
                    evidence.extend(str(x) for x in (
                        value.get("evidence_refs") or value.get("files")
                        or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        # The latest verified result is the report's primary evidence. Historical
        # experiments remain indexed, but must not crowd or silently redefine it.
        primary_paths = set(evidence)
        prior_verified = []
        from partner.kernel import storage as _storage
        for previous_record in _storage.related_jobs(self.root,job.root_event_id):
            previous_job = _storage.build_jobrecord(previous_record)
            if (previous_job and previous_job.root_event_id == job.root_event_id
                    and previous_job.flow_type == 'project_iteration' and previous_job.flow_id
                    and previous_job.updated_at and job.updated_at
                    and previous_job.updated_at <= job.updated_at):
                try:
                    previous_flow = self.store.load(previous_job.flow_id)
                    verification = previous_flow.node_outputs.get('verify', {})
                    if verification.get('business_delta'):
                        refs = verification.get('evidence_refs') or []
                        evidence.extend(refs)
                        prior_verified.append((previous_job.updated_at, refs))
                except (OSError, ValueError):
                    pass
        # (2026-10-25) 修复跨 job 证据污染：prior_verified 只能补充、不能替换
        # 当前 flow 自己产出的来源证据。此前 st75 的 PDF 因主 flow verify 无
        # business_delta 而把 primary 换成旧 job（st74）的 verify 证据，导致
        # 报告引用 4 篇旧来源、与 st75 子 flow 新检索的 3 篇 2025 论文矛盾。
        if (not flow.node_outputs.get('verify', {}).get('business_delta') and prior_verified
                and not any(str(x).endswith(('source.txt', 'source.bin')) for x in primary_paths)):
            primary_paths = set(str(a.get('path') if isinstance(a, dict) else a)
                                for a in job.attachments)
            primary_paths.update(max(prior_verified, key=lambda item:item[0])[1])
        primary_paths.update(inherited_evidence)
        # 去重 + 排除 "执行结果.md" / .tmp / 不存在的路径
        seen = set()
        filtered = []
        for x in dict.fromkeys(evidence):
            if not x or x in seen:
                continue
            seen.add(x)
            if x.endswith("执行结果.md") or x.endswith(".tmp"):
                continue
            if not os.path.isfile(x):
                continue
            try:
                if os.path.getsize(x) == 0:
                    continue
            except OSError:
                continue
            filtered.append(x)
        indexed = []
        seen_hashes = set()
        for raw in filtered:
            with open(raw, 'rb') as handle:
                digest = _file_sha256(handle)
            indexed.append({'path':raw, 'sha256':digest,
                            'role':'primary' if raw in primary_paths else 'historical'})
        priorities={'.json':0,'.csv':1,'.py':2,'.md':3,'.txt':3,'.smi':4,'.sdf':4,'.png':5,'.jpg':5}
        evidence=[]
        for row in sorted(indexed, key=lambda r:priorities.get(Path(r['path']).suffix.lower(),6)):
            if row['role'] != 'primary':continue
            if row['sha256'] in seen_hashes:continue
            seen_hashes.add(row['sha256'])
            evidence.append(row['path'])
            if len(evidence)>=40:break
        context_refs = [doc['path'] for item in (flow.node_outputs.get('inspect', {}).get('semantic_output', {}).get('local_input_context') or [])
                        for doc in item.get('documents', []) if doc.get('path')]
        if supersedes_report and prior_report:
            context_refs.extend(prior_contract.get('context_refs') or [])
        report_job = JobRecord(
            job_id=f"job_{uuid.uuid4().hex[:16]}",
            project_id=job.project_id, title=job.title,
            request=(f"【生成报告】项目「{job.project_id}」本次有界运行已结束。"
                     f"由 Event 分别生成结果总结和运行总结，整理真实结论与证据形成中文 PDF，"
                     f"并在交付消息中明确包含结果总结和运行总结。"),
            route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
            persona_hint=job.persona_hint, origin_instance=job.origin_instance,
            assigned_instance=job.assigned_instance,
            intake_instance_id=job.intake_instance_id or job.assigned_instance,
            status="queued", created_at=now, updated_at=now,
            report_policy=job.report_policy,
            attachments=job.attachments,
            root_event_id=job.root_event_id,
            intent_contract={"notification_kind": "final", "force": True,
                             "source_job_id": job.job_id,
                             "execution_constraints": dict(
                                 (job.intent_contract or {}).get("execution_constraints") or {}),
                             "supersedes_report": supersedes_report,
                             "revision_source": revision_source, "review_feedback": review_feedback,
                             "reissue_source": reissue_source,
                             "evidence_ids": evidence_ids, "figure_manifest": figure_manifest,
                             "evidence_refs": evidence, "context_refs": context_refs,
                             "original_request": job.intent_contract.get("original_request") or job.request},
        )
        from partner.runtime.action_execution import write_json
        manifest = self.root/'state/application/report_evidence'/f"{report_job.job_id}.json"
        write_json(manifest, {'role':'evidence index, not a new experiment', 'files':indexed})
        report_job.intent_contract['context_refs'].append(str(manifest))
        definition = self.flows.get("pdf_report_reissue" if reissue_source else
                                    "pdf_report_revision" if revision_source else "pdf_report")
        if definition is None:
            return
        flow_state = self.controller.start(
            definition, catalog_version=self.catalog.version,
            task_id=report_job.job_id, project_id=report_job.project_id,
            instance_id=report_job.intake_instance_id,
            builtin_catalog_version=self.catalog.builtin_version,
        )
        flow_state.root_event_id = job.root_event_id
        self.store.save(flow_state)
        report_job.flow_id = flow_state.flow_id
        report_job.flow_type = flow_state.flow_type
        report_job.ready_event_ids = list(flow_state.ready_node_ids)
        self._enqueue_followup(report_job)
        return report_job.job_id

    def _enqueue_followup(self, job):
        # New work has no lease; it must be claimed independently by a worker.
        from partner.kernel import storage as _storage
        repo=_storage.job_repository(self.root)
        if repo.get_record(job.job_id):raise RuntimeError('followup already exists')
        # (2026-10-26 问题83p) 风暴熔断：同一根请求（root_event_id）下已有
        # >=2 个 failed flow 时，禁止继续排队续轮/跟进 job——failed→新job→
        # 再 failed 的无限循环会打爆 worker（实测 10-30 秒一个 project_iteration
        # 全部 failed，全因 execute 无输入）。失败 root 转为等待人工/下轮修复，
        # 而不是自动重试。
        if job.root_event_id and job.flow_type != 'pdf_report':
            # (2026-10-26 问题84c-3) pdf_report 是终态收尾 job（用户要的最终
            # PDF），不是续轮/跟进业务 job——风暴 guard 不得拦截它，否则
            # root 一旦累计 2 个 failed flow（含被幽灵回收标 failed 的空转
            # flow），用户明确要的最终 PDF 将永远无法入队（84h/84i/84j 实证
            # 丢报告的最后一块硬闸）。
            _flows_dir = self.root / 'state/event_flows'
            _failed = 0
            try:
                if _flows_dir.is_dir():
                    for _ff in _flows_dir.glob('flow_*.json'):
                        try:
                            _fs = json.loads(_ff.read_text(encoding='utf-8'))
                            if (str(_fs.get('root_event_id') or '') == job.root_event_id
                                    and _fs.get('status') == 'failed'
                                    # 幽灵 flow（无任何节点输出/无失败节点）是
                                    # 回收标记，不是真实业务失败，不计入风暴计数
                                    and (_fs.get('failed_node_ids') or [])):
                                _failed += 1
                        except (OSError, ValueError, TypeError):
                            continue
            except Exception:
                _failed = 0
            if _failed >= 2:
                logger.warning(
                    "storm guard: root %s already has %d failed flows; refuse enqueue %s",
                    job.root_event_id, _failed, job.job_id)
                return
        repo.upsert_from_record(job.to_dict(),actor='enqueue_followup',
            projection_path=self.jobs_dir/f'{job.job_id}.json')
        for item in repo.outbox_pending():
            if item['job_id']==job.job_id:repo.outbox_emit_legacy_json(item['seq'])

    def _explicit_pdf_requested(self, job: JobRecord) -> bool:
        """Whether the request explicitly asked for a PDF report.

        单入口设计（2026-12-08）：``complete`` 不再自动生成 PDF。只有调用方
        显式要求时才启动独立 pdf_report flow：
        ``execution_constraints.report_pdf is True`` 或 ``mode == "report"``。
        """
        contract = job.intent_contract or {}
        constraints = contract.get("execution_constraints")
        if isinstance(constraints, dict) and constraints.get("report_pdf") is True:
            return True
        return str(contract.get("mode") or "") == "report"

    def _maybe_continue_iteration(self, job: JobRecord) -> None:
        """Cycle exit: ``continue`` enqueues one bounded round, ``complete`` wraps up.

        单入口设计（2026-12-08）：route 只保留 continue / complete 两个语义值
        （旧枚举 continue_project 等在 worker 边界归一）；所有 flow 不设
        continuation 节点，轮次是否继续统一由本出口判定。complete 只收尾出
        结果，**不再自动 enqueue pdf_report / enqueue_work 报告 job**；PDF 只在
        请求显式要求时由 ``_maybe_start_report`` 启动。
        """
        if job.status=='failed' and job.flow_type.startswith('pdf_report'):
            from partner.runtime.wait_notifications import enqueue_report_failure
            enqueue_report_failure(self,job)
            return
        if job.status != "completed" or not self.shared_mode or job.flow_type not in {"project_iteration", "new_project", "active_learning"}:
            if job.status == "failed" and self.shared_mode and job.flow_type in {"project_iteration", "new_project", "active_learning"}:
                logger.info("cont-decision %s failed job passes gate to wrap-up", job.job_id)
            else:
                logger.warning("cont-decision early-return gate for %s: status=%s shared=%s ftype=%s",
                               job.job_id, job.status, self.shared_mode, job.flow_type)
                return
        try:
            flow = self.store.load(job.flow_id)
        except Exception as exc:
            logger.warning("cont-decision load flow %s failed: %s", job.flow_id, exc)
            return
        explicit_pdf = self._explicit_pdf_requested(job)
        if job.status == 'failed':
            # 失败也要诚实收尾：explicit PDF 才补报告，否则结束。
            if explicit_pdf:
                logger.info("cont-decision %s job-failed explicit-pdf -> start report", job.job_id)
                self._maybe_start_report(job)
            else:
                logger.info("cont-decision %s job-failed -> wrap-up (no auto report)", job.job_id)
            return
        # 旧枚举归一：只有“继续”语义才创建下一轮。
        selected = str(flow.selected_route or "")
        if selected == "continue_project":
            selected = "continue"
        if selected != "continue":
            logger.info("cont-decision %s route=%s -> complete (wrap-up, no auto report)",
                        job.job_id, flow.selected_route)
            if explicit_pdf:
                logger.info("cont-decision %s explicit-pdf -> start report", job.job_id)
                self._maybe_start_report(job)
            return
        # 证据驱动收敛兜底：route 说 continue、但 flow 没给出任何具体可执行的
        # 下一步时，不空转一轮，直接判 complete。
        next_question = ""
        next_candidates: list = []
        try:
            reflect = flow.node_outputs.get("reflect", {})
            route_out = flow.node_outputs.get("route", {})
            refl_sem = reflect.get("semantic_output", {}) if isinstance(reflect, dict) else {}
            route_sem = route_out.get("semantic_output", {}) if isinstance(route_out, dict) else {}
            next_question = str(refl_sem.get("next_question") or "")
            next_candidates = list(route_sem.get("next_event_candidates") or [])
        except Exception:
            pass
        followup = (next_candidates[0] if next_candidates else "") or next_question
        if not followup:
            logger.info("cont-decision %s route=continue but no concrete next step -> complete",
                        job.job_id)
            if explicit_pdf:
                self._maybe_start_report(job)
            return
        from partner.kernel import storage as _storage
        count = len(_storage.related_jobs(self.root, job.root_event_id))
        # Bounded iteration: default 3 rounds (tightened), config may raise it for
        # long research projects; the request budget can lower it further.
        try:
            runtime = json.loads((self.root/'config/partner_config.json').read_text()).get('runtime') or {}
            max_rounds = max(1, min(50, int(runtime.get('project_iteration_max_rounds', 3))))
        except (OSError, ValueError, TypeError):
            max_rounds = 3
        from partner.runtime.request_budget import round_limit, expired
        max_rounds = round_limit(job.intent_contract, max_rounds)
        if count >= max_rounds or expired(job.intent_contract):
            logger.info("cont-decision %s rounds=%s/%s budget_expired=%s -> complete",
                        job.job_id, count, max_rounds, expired(job.intent_contract))
            if explicit_pdf:
                self._maybe_start_report(job)
            return
        import uuid
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        # halt marker：已取消的根任务链不得再续出新 flow。
        _halt_marker = self.root / 'state/event_flows/.halted_roots' / str(job.root_event_id or '')
        try:
            if _halt_marker.exists():
                logger.info("cont-decision %s root halted -> no resurrection", job.job_id)
                return
        except Exception:
            pass
        # cancel 断链：同 root 下已有 cancelled job 时不再续轮（避免幽灵复活）。
        try:
            from partner.kernel import storage as _storage
            _jrepo = _storage.connect_existing_jobs(self.root)
            _cancelled = int(_jrepo.db_path and 0) or 0
            _conn = _jrepo.db_path and __import__('sqlite3').connect(str(_jrepo.db_path))
            if _conn is not None:
                _cancelled = _conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE root_event_id=? AND status='cancelled'",
                    (job.root_event_id,)).fetchone()[0]
                _conn.close()
        except Exception:
            _cancelled = 0
        if _cancelled:
            logger.info("cont-decision %s chain cancelled (root=%s) -> stop followup", job.job_id, job.root_event_id)
            return
        # 收集上一轮产物路径（真实证据），下一轮 request 直接列在 prompt 里。
        prev_evidence = []
        try:
            for nid in ("init", "execute", "verify", "reflect"):
                v = flow.node_outputs.get(nid, {})
                if isinstance(v, dict):
                    sem = v.get("semantic_output", {}) if isinstance(v.get("semantic_output"), dict) else {}
                    prev_evidence.extend(str(x) for x in (v.get("evidence_refs") or v.get("files")
                                                          or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        prev_evidence = [x for x in dict.fromkeys(prev_evidence) if x][:5]
        prev_block = ("\n上一轮已留证据（先核验再复用，失败或不适用的结果不能当成有效输入）：\n  - " +
                      "\n  - ".join(prev_evidence)) if prev_evidence else ""
        followup_block = (f"\n仲裁器提出的下一步建议（不是用户约束，可根据原始目标和实际预算修正）：{followup}" if followup else "")
        request = (
            f"【继续迭代 · 第 {count + 1}/{max_rounds} 轮 · 必须产生新证据】"
            f"原始目标：{job.intent_contract.get('original_request') or job.request}\n"
            f"项目「{job.project_id}」上一轮流程已结束，业务成败以验证回执为准。{followup_block}"
            f"{prev_block}"
            "\n【硬约束】本轮 execute 必须产生可核验的新实验数据或具体问题的解决证据，并保存到 work_dir。"
            "文件数量或改名复制不算进展；请保存可解析的数据以及可复现脚本、命令和真实指标。"
            "如果无法产出真文件（如输入不可用、缺工具），必须在 reflect 中说明失败原因，"
            "并由下一轮真正推进，禁止用 'ls / find / 探索环境' 作为有效动作。"
        )
        next_job = JobRecord(
            job_id=f"job_{uuid.uuid4().hex[:16]}",
            project_id=job.project_id, title=job.title,
            request=request,
            route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
            persona_hint=job.persona_hint, origin_instance=job.origin_instance,
            assigned_instance=job.assigned_instance,
            intake_instance_id=job.intake_instance_id or job.assigned_instance,
            status="queued", created_at=now, updated_at=now,
            report_policy=job.report_policy,
            attachments=job.attachments,
            root_event_id=job.root_event_id,
            intent_contract={"original_request":job.intent_contract.get("original_request") or job.request,
                # mode 显式标注续轮类型，避免 /api/jobs 把续轮 job 误投影成
                # route=enqueue_work 的报告 job。
                "mode":"project_iteration",
                "execution_constraints":dict(job.intent_contract.get('execution_constraints') or {}),
                "previous_artifact_hashes":list(set((job.intent_contract.get("previous_artifact_hashes") or []) +
                    [row.get("sha256", "") for row in (flow.node_outputs.get("verify", {}).get("semantic_output", {}).get("evidence") or [])]))},
        )
        definition = self.flows.get("project_iteration")
        flow_state = self.controller.start(
            definition, catalog_version=self.catalog.version,
            task_id=next_job.job_id, project_id=next_job.project_id,
            instance_id=next_job.intake_instance_id,
            builtin_catalog_version=self.catalog.builtin_version,
        )
        flow_state.root_event_id = job.root_event_id
        self.store.save(flow_state)
        next_job.flow_id = flow_state.flow_id
        next_job.flow_type = flow_state.flow_type
        next_job.ready_event_ids = list(flow_state.ready_node_ids)
        self._enqueue_followup(next_job)

    # NOTE: single-entry design (2026-12-08) removed the old "route != continue →
    # start pdf_report / enqueue_work" wrap-up branches. _maybe_start_report is now
    # only reachable when the request explicitly asked for a PDF report.

def run_instance_event_worker(workspace: str, instance_id: str) -> None:
    asyncio.run(EventWorker(workspace, instance_id).run_forever())
