"""EventWorker mixin: worker_sweeps (split 2026-12-10).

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


class SweepMixin:
    """EventWorker methods for worker_sweeps."""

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
        """Reap ghost flows incrementally, with a shared single-sweeper lock.

        The flow store holds hundreds of large JSON files (496 files / ~200 MB
        on CPU-3 in Dec 2025).  The previous implementation re-read and parsed
        every file every 15 s in every worker, which alone burned most of a CPU
        core.  Now:

        * every file is stat-ed; only files whose (inode, size, mtime_ns)
          signature changed are read and parsed;
        * the parsed minimal metadata (status/updated_at/task_id/flow_id) is
          cached on disk so restarts and other workers warm-start without a
          full re-read;
        * only cached ``running`` flows whose ``updated_at`` exceeds the
          threshold trigger the (full) load + reap path;
        * a non-blocking file lock plus last-sweep stamp makes N workers share
          one sweep instead of sweeping N times;
        * a flow whose Job is still running/active is left alone; only terminal
          or missing Jobs are reaped.

        Cold-cache start still reads old files once; ``scripts/runtime/
        archive_old_flows.py`` can move old terminal flows out of the hot
        directory without deleting them.
        """
        from datetime import datetime as _dt, timezone as _tz
        now = _dt.now(_tz.utc).timestamp()
        threshold = float(os.environ.get("PARTNER_STALE_FLOW_SECONDS", "1200"))
        interval = max(1.0, float(os.environ.get("PARTNER_FLOW_SWEEP_SECONDS", "15")))
        reaped = False
        root = Path(getattr(self, "root", ".")).expanduser().resolve()
        lock_path = root / "state/event_runtime/flow_sweep.lock"
        cache_path = root / "state/event_runtime/flow_sweep_cache.json"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lock_handle = lock_path.open("a+")
        except OSError:
            return False
        try:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False  # another worker is sweeping right now
            cache: dict[str, Any] = {}
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
                    cache = loaded
            except (OSError, ValueError):
                cache = {}
            files = cache.setdefault("files", {})
            last_sweep = float(cache.get("last_sweep_at") or 0.0)
            # Shared sweep: if another slot just did it, skip; still allow a
            # sweep on cold start (no cache yet).
            if files and last_sweep and (now - last_sweep) < max(1.0, interval * 0.75):
                return False
            cache_dirty = False
            seen: set[str] = set()
            reaped_any = False
            try:
                entries = list(os.scandir(self.store.directory))
            except OSError:
                entries = []
            for entry in entries:
                if not entry.name.endswith(".json") or entry.name.startswith("."):
                    continue
                seen.add(entry.name)
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                signature = [int(stat.st_ino), int(stat.st_size), int(stat.st_mtime_ns)]
                meta = files.get(entry.name)
                if isinstance(meta, dict) and meta.get("sig") == signature:
                    if meta.get("status") != "running":
                        continue
                else:
                    # Cold/uncached file: a file modified within the timeout
                    # cannot be a stale running flow; defer reading it until
                    # its mtime ages (unless it was already known running).
                    if meta is None and (now - stat.st_mtime) <= threshold:
                        continue
                    try:
                        raw = json.loads(Path(entry.path).read_text(encoding="utf-8-sig"))
                    except Exception:  # noqa: BLE001
                        files[entry.name] = {"sig": signature, "status": "invalid",
                                             "updated_ts": 0.0, "task_id": "",
                                             "flow_id": entry.name[:-5]}
                        cache_dirty = True
                        continue
                    updated = str(raw.get("updated_at") or "")
                    try:
                        updated_ts = _dt.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
                    except (ValueError, TypeError):
                        updated_ts = 0.0
                    meta = {"sig": signature,
                            "status": str(raw.get("status") or ""),
                            "updated_ts": updated_ts,
                            "task_id": str(raw.get("task_id") or ""),
                            "flow_id": str(raw.get("flow_id") or entry.name[:-5])}
                    files[entry.name] = meta
                    cache_dirty = True
                    if meta["status"] != "running":
                        continue
                # Cached running flow: only re-read/reap once timeout is hit.
                if not meta.get("updated_ts") or (now - float(meta["updated_ts"])) <= threshold:
                    continue
                job_id = str(meta.get("task_id") or "")
                job_path = self.jobs_dir / f"{job_id}.json"
                job_terminal = False
                if job_path.is_file():
                    job = self._load_job(job_path)
                    job_terminal = bool(job and job.status in {"failed", "completed", "cancelled"})
                else:
                    # job file missing (cleanup/archive) and flow idle beyond
                    # threshold -> orphan flow, reap without a job file.
                    job_terminal = True
                if not job_terminal:
                    continue
                state = self.store.load(str(meta.get("flow_id") or entry.name[:-5]))
                state.status = "failed"
                state.error = "stale_flow_reaped: job terminal, flow not updated for %ss" % int(threshold)
                self.store.save(state)
                logger.warning("stale flow reaped: %s (job %s terminal, no update for %ss)",
                               state.flow_id, job_id, int(threshold))
                files.pop(entry.name, None)  # signature changes after save
                cache_dirty = True
                reaped = True
                reaped_any = True
            for name in list(files):
                if name not in seen:
                    files.pop(name, None)
                    cache_dirty = True
            cache["version"] = 1
            cache["last_sweep_at"] = now
            cache["files"] = files
            # Persist the shared last-sweep stamp even on a clean sweep so the
            # other worker slots skip rather than each re-statting the store.
            cache_dirty = True
            if cache_dirty or reaped_any:
                try:
                    import tempfile as _tempfile
                    handle, tmp_name = _tempfile.mkstemp(prefix=".flow-sweep-", dir=str(cache_path.parent))
                    with os.fdopen(handle, "w", encoding="utf-8") as stream:
                        json.dump(cache, stream, ensure_ascii=False, separators=(",", ":"))
                    os.replace(tmp_name, cache_path)
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 - reaping is best-effort, never blocks the loop
            pass
        finally:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            lock_handle.close()
        return reaped
