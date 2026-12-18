"""EventWorker mixin: worker_claim (split 2026-12-10).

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


class ClaimMixin:
    """EventWorker methods for worker_claim."""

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

    def _pid_alive(pid: int) -> bool:
        # os.kill(pid, 0) terminates the process on Windows; use the compat helper.
        from partner._compat import pid_alive
        return pid_alive(pid)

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

