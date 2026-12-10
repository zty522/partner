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

