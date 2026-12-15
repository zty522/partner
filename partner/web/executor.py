"""In-process Job executor for the web console.

The web console used to need an external ``run_instance_native_runtime.py``
process plus three ``shared_worker`` processes.  The jobs are just rows in
the shared SQLite queue, so the web process can poll the same queue itself:
:class:`WebExecutor` starts ``N`` daemon threads, each running one
``EventWorker`` in ``shared_mode``.  Duplicate execution and crash recovery
are handled by the worker's own lease/fencing mechanism, so a thread that
dies (or a web restart) simply resumes whatever is still leased or queued.

Defaults: ``runtime.web_worker_count`` in ``<workspace>/config/partner_config.json``
(falling back to 2).  ``PARTNER_WEB_WORKER_COUNT`` overrides it, and ``0``
disables in-process execution entirely (external-worker mode).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("partner.web.executor")

DEFAULT_WORKER_COUNT = 2
MAX_WORKER_COUNT = 8
RESTART_DELAY_SECONDS = 2.0
POLL_SECONDS = 0.5
INSTANCE_PREFIX = "shared"


def _read_configured_count(workspace: Path) -> int | None:
    path = Path(workspace).expanduser().resolve() / "config" / "partner_config.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        return None
    value = runtime.get("web_worker_count")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_worker_count(workspace: Path | str, override: int | None = None) -> int:
    env_value = os.environ.get("PARTNER_WEB_WORKER_COUNT", "").strip()
    if env_value.lstrip("-").isdigit():
        count: int | None = int(env_value)
    elif override is not None:
        count = int(override)
    else:
        count = _read_configured_count(Path(workspace))
    if count is None:
        count = DEFAULT_WORKER_COUNT
    return max(0, min(count, MAX_WORKER_COUNT))



STALE_RUNNING_ERROR = "interrupted: worker lost"
# A running job whose lease has not been renewed for this long is considered
# abandoned (workers renew every 60s while they are alive).
LEASE_STALE_GRACE_SECONDS = 90.0


def _stale_running_where(lease_grace_seconds: float, *,
                         now: float | None = None) -> tuple[str, list[Any]]:
    """SQL predicate for running Jobs that may have lost their owner.

    A NULL lease is *not* proof of death: the shared worker releases the Job
    lease while it waits for a durable background action (the lease is cleared
    by ``_release_claim`` but the Job stays ``running``).  Such a Job gets the
    same grace window as a missing heartbeat, measured from ``updated_at``.
    Only an explicit orphan sweep (grace == 0) treats every missing lease as
    immediately stale; even then a live background action is protected by
    ``_background_action_alive`` in the caller.
    """
    stamp = time.time() if now is None else float(now)
    grace = max(0.0, float(lease_grace_seconds))
    cutoff = stamp - grace
    if grace <= 0:
        where = "status = 'running' AND (lease_expiry IS NULL OR lease_expiry < ?)"
        return where, [cutoff]
    where = ("status = 'running' AND ("
             "(lease_expiry IS NOT NULL AND lease_expiry < ?) OR "
             "(lease_expiry IS NULL AND COALESCE(updated_at, started_at, created_at, 0) < ?))")
    return where, [cutoff, cutoff]


def _background_action_alive(root: Path, job_id: str, *,
                             now: float | None = None) -> bool:
    """Whether ``job_id`` has a live durable background action.

    While a shared worker waits on an action subprocess it releases the Job
    lease; the action's own task receipt is the liveness signal.  A finished,
    timed-out, or dead-process action is not alive and must not shield the Job
    from recovery.
    """
    from partner.runtime.background_actions import TERMINAL, identity

    stamp = time.time() if now is None else float(now)
    directory = Path(root) / "state" / "event_runtime" / "background"
    if not directory.is_dir():
        return False
    for task_path in directory.glob("*/task.json"):
        try:
            row = json.loads(task_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict) or str(row.get("job_id") or "") != str(job_id):
            continue
        if str(row.get("status") or "") in TERMINAL:
            continue
        try:
            deadline = float(row.get("deadline") or 0.0)
        except (TypeError, ValueError):
            deadline = 0.0
        if deadline and deadline <= stamp:
            continue
        try:
            pid = int(row.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid:
            if identity(pid) == row.get("process_start"):
                return True
            continue
        # The action row exists but the subprocess pid has not been recorded
        # yet (a narrow window in BackgroundActions.submit).  Only trust it
        # while it is freshly created.
        try:
            created = float(row.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        if created and stamp - created < 30.0:
            return True
    return False


def recover_stale_jobs(workspace: Path | str,
                       lease_grace_seconds: float | None = None) -> int:
    """Finalize ``running`` jobs whose worker/lease vanished.

    A worker renews its lease every 60s; a job still ``running`` with an
    expired (or missing) lease and no live owner has no chance of finishing,
    because workers only claim ``queued`` rows.  At web startup we truthfully
    mark those rows ``failed`` with ``STALE_RUNNING_ERROR`` instead of leaving
    a forever-"running" ghost.  ``lease_grace_seconds`` widens the grace window
    for setups whose workers renew less often; ``recover_orphaned_jobs`` keeps
    the historical behavior of recovering every running row immediately.
    """
    from partner.index.job_repository import init as _init_jobs
    from partner.index.sqlite_base import get_connection

    grace = LEASE_STALE_GRACE_SECONDS if lease_grace_seconds is None \
        else float(lease_grace_seconds)
    root = Path(workspace).expanduser().resolve()
    repo = _init_jobs(root)
    conn = get_connection(repo.db_path)
    now = time.time()
    where, params = _stale_running_where(grace, now=now)
    rows = conn.execute(
        f"SELECT job_id, lease_owner, updated_at, lease_expiry FROM jobs WHERE {where}",
        params).fetchall()
    if not rows:
        return 0
    import json as _json
    recovered = 0
    for row in rows:
        job_id = row["job_id"]
        if _background_action_alive(root, job_id, now=now):
            logger.info("web executor: keeping running job %s; background action is alive",
                        job_id)
            continue
        owner = row["lease_owner"] or "unknown-worker"
        try:
            conn.execute("BEGIN")
            cur = conn.execute(
                f"""UPDATE jobs SET status = 'failed', error = ?, finished_at = ?,
                updated_at = ?, lease_owner = NULL, lease_expiry = NULL
                WHERE job_id = ? AND {where}""",
                [STALE_RUNNING_ERROR, now, now, job_id, *params],
            )
            conn.execute("COMMIT")
            if cur.rowcount == 0:
                continue
        except Exception:
            conn.execute("ROLLBACK")
            raise
        try:
            conn.execute("BEGIN")
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, 'web.executor.recover', 'finalize', 'running', 'failed', 0, ?)""",
                (job_id, now, _json.dumps({"reason": STALE_RUNNING_ERROR,
                                           "previous_owner": owner},
                                          ensure_ascii=False, sort_keys=True)),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        recovered += 1
        projection = root / "state" / "application" / "jobs" / f"{job_id}.json"
        try:
            if projection.exists():
                payload = _json.loads(projection.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and payload.get("status") == "running":
                    payload["status"] = "failed"
                    payload["error"] = STALE_RUNNING_ERROR
                    payload["finished_at"] = now
                    payload["updated_at"] = now
                    projection.write_text(
                        _json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        except (OSError, ValueError):
            logger.warning("web executor: could not rewrite projection for %s",
                           job_id, exc_info=True)
    if recovered:
        logger.warning("web executor: finalized %d stale running job(s)", recovered)
    return recovered


def recover_orphaned_jobs(workspace: Path | str) -> int:
    """Backwards-compatible alias: recover every running job (no lease grace)."""
    return recover_stale_jobs(workspace, lease_grace_seconds=0.0)

DEFAULT_RECOVERY_INTERVAL_SECONDS = 30.0


def run_stale_recovery_once(workspace: Path | str) -> dict[str, Any]:
    """Recover expired orphan Jobs and align their conversation bubbles."""

    workspace = Path(workspace).expanduser().resolve()
    recovered = recover_stale_jobs(workspace)
    turns: dict[str, Any] = {}
    if recovered:
        try:
            from partner.web.turn import recover_interrupted_turns

            turns = recover_interrupted_turns(workspace)
        except Exception:  # noqa: BLE001 - recovery must not crash the executor
            logger.exception("stale recovery: conversation alignment failed")
    return {"jobs": recovered, "turns": turns}


def start_stale_recovery_thread(workspace: Path | str, *,
                                interval_seconds: float = DEFAULT_RECOVERY_INTERVAL_SECONDS,
                                stop_event: threading.Event | None = None) -> threading.Thread:
    """Periodic orphan recovery for a long-running external executor."""

    workspace = Path(workspace).expanduser().resolve()
    stop = stop_event or threading.Event()

    def _loop() -> None:
        while not stop.wait(max(1.0, float(interval_seconds))):
            try:
                result = run_stale_recovery_once(workspace)
                if result.get("jobs"):
                    logger.warning("periodic stale recovery: %s", result)
            except Exception:  # noqa: BLE001 - recovery is best-effort
                logger.exception("periodic stale recovery failed")

    thread = threading.Thread(target=_loop, name="partner-stale-recovery", daemon=True)
    thread.start()
    return thread


class WebExecutor:
    """Runs the shared Job queue inside the web process."""

    def __init__(self, workspace: Path | str, *, worker_count: int | None = None,
                 poll_seconds: float = POLL_SECONDS,
                 restart_delay: float = RESTART_DELAY_SECONDS) -> None:
        self.workspace = str(Path(workspace).expanduser().resolve())
        self.worker_count = resolve_worker_count(self.workspace, worker_count)
        self.poll_seconds = float(poll_seconds)
        self.restart_delay = float(restart_delay)
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._workers: dict[int, Any] = {}
        self._started = False

    # -- lifecycle ---------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._started and not self._stopping.is_set()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        if self.worker_count > 0:
            try:
                recover_stale_jobs(self.workspace)
            except Exception:  # noqa: BLE001 - recovery must not block serving
                logger.exception("web executor: stale job recovery failed")
        with self._lock:
            self._stopping.clear()
            for index in range(self.worker_count):
                thread = threading.Thread(
                    target=self._slot_loop,
                    args=(index,),
                    name=f"partner-web-worker-{index}",
                    daemon=True,
                )
                self._threads.append(thread)
        for thread in self._threads:
            thread.start()
        logger.info("web executor started: %d in-process worker(s), workspace=%s",
                    self.worker_count, self.workspace)

    def stop(self, timeout: float = 15.0) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
            self._stopping.set()
            threads = list(self._threads)
            workers = list(self._workers.values())
            self._threads = []
            self._workers = {}
        for worker in workers:
            try:
                worker.stop()
            except Exception:  # noqa: BLE001
                logger.warning("web executor: worker.stop() failed", exc_info=True)
        deadline = time.monotonic() + max(0.1, float(timeout))
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        logger.info("web executor stopped (%d worker(s))", len(threads))

    # -- thread body -------------------------------------------------------
    def _slot_loop(self, index: int) -> None:
        from partner.runtime.event_worker import EventWorker

        while not self._stopping.is_set():
            worker = None
            try:
                worker = EventWorker(
                    self.workspace,
                    instance_id=f"{INSTANCE_PREFIX}-{index}",
                    shared_mode=True,
                )
                with self._lock:
                    self._workers[index] = worker
                asyncio.run(worker.run_forever(poll_seconds=self.poll_seconds))
                if not self._stopping.is_set():
                    logger.warning("web executor worker %d exited loop; restarting", index)
            except Exception:  # noqa: BLE001 - one bad job must not kill the web process
                if self._stopping.is_set():
                    break
                logger.exception("web executor worker %d crashed; restarting in %.1fs",
                                 index, self.restart_delay)
            finally:
                with self._lock:
                    self._workers.pop(index, None)
            if self._stopping.is_set():
                break
            self._stopping.wait(self.restart_delay)


__all__ = ["WebExecutor", "recover_orphaned_jobs", "recover_stale_jobs",
           "run_stale_recovery_once", "start_stale_recovery_thread",
           "STALE_RUNNING_ERROR", "LEASE_STALE_GRACE_SECONDS",
           "resolve_worker_count", "DEFAULT_WORKER_COUNT",
           "POLL_SECONDS", "RESTART_DELAY_SECONDS"]
