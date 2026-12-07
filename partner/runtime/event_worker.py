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

from partner.adapters.adapter import create_adapter
from partner.application.models import JobRecord
from partner.event_fabric import EventFlowController, EventFlowStore, EventLedger, EventSummary, EventRunResult, build_catalog
from partner.event_fabric.runner import EventFlowRunner
from partner.event_flows import build_flow_registry

logger = logging.getLogger("partner.runtime.event_worker")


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
    # ADR 0100: which QQ Bot originally accepted this Job.  Has a default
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
        self.adapter = create_adapter(
            str(config.get("backend") or "hermes"), str(self.instance_workspace),
            model=config.get("model"), provider=config.get("provider"),
        )
        self.catalog = build_catalog(workspace=self.root)
        self.flows = build_flow_registry(workspace=self.root)
        self.store = EventFlowStore(self.root)
        self.controller = EventFlowController(self.store)
        self.ledger = EventLedger(self.root)
        self.runner = EventFlowRunner(
            catalog=self.catalog, ledger=self.ledger, controller=self.controller)
        self.jobs_dir = self.root / "state/application/jobs"
        self.lock_dir = self.jobs_dir / "_locks"
        self._lock_held: str | None = None
        self._stopping = False
        if self.shared_mode:
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            self._cleanup_stale_locks()
        # Install index fast-paths (idempotent, safe to call per worker).
        try:
            from partner.index.ledger_patch import install_at_event_worker_init
            from partner.index.worker_patch import install_job_repository_path_on_event_worker
            install_at_event_worker_init()
            install_job_repository_path_on_event_worker()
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
            from partner.index.job_repository import init as _init_jobs
            repo = _init_jobs(self.root)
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
            from partner.index.job_repository import init as _init_jobs
            record = _init_jobs(self.root).get_record(self.root_job_id) or {}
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
        # 已持有锁的 job 在取消后仍把 flow 跑完并继续发 QQ 消息（幽灵 flow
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
        if (job.flow_type in {'project_iteration','new_project','browser_video_learning','xhs_authoring'}
                and expired(job.intent_contract) and not state.waiting_task_id):
            state.status = 'paused'
            self.store.save(state)
            job.status = 'paused'
            job.error = '本次观察时段结束，停止新增业务动作；目标是否达成以已有证据为准。'
            self._save_job(job)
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
                # "delivery_ack:<node>" — waiting for the QQ channel receipt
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
                        from partner.evolution.single_step_foresight import resolve_foresight as _sf_resolve_w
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
            from partner.events.cycle import enrich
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
            from partner.projects.session_context import SessionContext
            from partner.projects.dynamic_project_registry import DynamicProjectRegistry
            if DynamicProjectRegistry(workspace_root=self.root).get_brief_summary(job.project_id):
                origin = job.intake_instance_id or job.origin_instance or job.persona_hint
                SessionContext(workspace_root=self.root).bind(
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
            # (2026-11-04 世界模型自训) flow 收尾后增量重训先验，旁路不阻塞
            try:
                from partner.evolution.world_model_self_train import self_train
                self_train(self.root)
            except Exception:
                pass
        if node_id=='execute' and result.output.get('requested_child_flow') and not job.suspended_flows:
            from partner.runtime.domain_handoff import insert_video
            insert_video(self,job,result.flow_state,result.output['requested_child_flow'])
        if result.flow_state.flow_type == "project_iteration" and node_id == "route":
            semantic = result.output.get("semantic_output") if isinstance(result.output.get("semantic_output"), dict) else {}
            child_name = {"active_learning": "active_learning",
                          "self_evolution": "self_evolution"}.get(str(semantic.get("primary_route") or ""))
            if child_name:
                evidence = []
                for value in result.flow_state.node_outputs.values():
                    if isinstance(value, dict):
                        evidence.extend(str(x) for x in value.get("evidence_refs") or value.get("files") or [])
                child_definition = self.flows.get(child_name)
                child = self.controller.start(
                    child_definition, catalog_version=self.catalog.version,
                    task_id=job.job_id, project_id=job.project_id, instance_id=self.instance_id,
                    builtin_catalog_version=self.catalog.builtin_version)
                child.root_event_id = result.flow_state.root_event_id
                self.store.save(child)
                self.controller.suspend_for_child(
                    result.flow_state, resume_node_id="notify", child_flow_id=child.flow_id,
                    reason=f"selector inserted {child_name}")
                job.suspended_flows.append({
                    "parent_flow_id": result.flow_state.flow_id,
                    "child_flow_id": child.flow_id,
                    "context": {"evidence_refs": list(dict.fromkeys(evidence)),
                                "parent_flow_outputs": result.flow_state.node_outputs},
                })
                job.flow_id = child.flow_id; job.flow_type = child.flow_type
                job.ready_event_ids = list(child.ready_node_ids); job.status = "running"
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
                                from partner.event_flows.registry import build_flow_registry as _bfr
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
                self._release_claim()

    def _control_blocker(self, job: JobRecord | None = None) -> str | None:
        """Return 'stop'/'pause' when an unconsumed engine control applies.

        Controls are written by the instance's message thread on user
        instruction; they cross the process boundary to this worker.  When a
        job is given, controls for that job's instance are preferred, falling
        back to global controls (user-level stop/pause).
        """
        try:
            from partner.messaging.control import active_controls
            persona = ""
            if job is not None:
                persona = str(getattr(job, "assigned_instance", "") or getattr(job, "origin_instance", "") or "")
            controls = active_controls(self.root, persona_hint=persona or None)
            if not controls and persona:
                controls = active_controls(self.root)
        except Exception:  # noqa: BLE001
            return None
        for control in controls:
            kind = str(control.get("kind") or "")
            if kind in {"stop", "pause"}:
                return kind
        return None

    async def _run_with_lease(self, job):
        if not getattr(self, '_db_lease_owner', None):
            return await self._run_job_to_terminal(job)
        stop = threading.Event()
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(self._run_job_to_terminal(job))
        def heartbeat():
            while not stop.wait(10):
                try:
                    valid = self._renew_lease()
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

    async def _run_job_to_terminal(self, job: JobRecord) -> None:
        """Drive one claimed job through checkpoints until it reaches a
        terminal state (completed/failed/cancelled) or produces no work.
        A crash marks the job failed instead of re-claiming in a loop."""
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
            if not worked:
                # (2026-10-26 问题84c-2) flow 已 terminal 时 checkpoint 常返回
                # False（无 ready 节点），但 job 可能已 failed/completed——此时
                # 必须仍走收尾判定（failed+rd=true → 补 PDF），否则 84h/84i/84j
                # 缺最终报告的旧账永远无法在重放/回收时结清。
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
        """When a project_iteration flow completes with the selector's
        ``complete`` route, enqueue a PDF_REPORT job so the final milestone
        becomes a real Chinese PDF (report_decide → draft → pdf_render)."""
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
            from partner.index.resource_catalog import related_jobs
            for prev in related_jobs(self.root, job.root_event_id):
                if prev.get('flow_type') == 'pdf_report' and prev.get('status') in (
                        'queued', 'running', 'dispatched', 'pending'):
                    return None
        except Exception:
            pass
        # 收尾交付决策（LLM）优先：flow 内 report_decision 节点已由 LLM 判断
        # 本轮是否需要 PDF 报告。report_requested=False → 明确不生成（覆盖固定
        # report_policy）；report_requested=True → 生成；无该节点（旧版本 flow）
        # → 按 job.report_policy 兜底。
        try:
            rd = (flow.node_outputs or {}).get('report_decision') or {}
            rd_sem = rd.get('semantic_output') if isinstance(rd.get('semantic_output'), dict) else None
        except Exception:
            rd_sem = None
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
        # (2026-10-25) route 切子 flow（active_learning）后，PDF 证据必须包含
        # 子 flow 的产物（学习来源/逐篇总结），否则报告只反映主 flow 的检索
        # 结果，与消息内容（子 flow 的 A-MEM/MAST 学习结论）不一致。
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
        from partner.index.resource_catalog import related_jobs
        from partner.index.worker_patch import _build_jobrecord
        for previous_record in related_jobs(self.root,job.root_event_id):
            previous_job = _build_jobrecord(previous_record)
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
        from partner.index.job_repository import init
        repo=init(self.root)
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

    def _maybe_continue_iteration(self, job: JobRecord) -> None:
        """Honour a completed project_iteration flow's ``continue_project``
        decision by enqueueing the next iteration job.

        In the C1 shared-worker pool the instance is a pure transport and no
        longer runs the old instance-native loop, so the worker itself drives
        multi-round iteration.  A configurable cap per original request prevents a
        runaway loop; the selector's own ``complete`` route is the normal
        terminator.
        """
        if job.status=='failed' and job.flow_type.startswith('pdf_report'):
            from partner.runtime.wait_notifications import enqueue_report_failure
            enqueue_report_failure(self,job)
            return
        if job.status == 'completed' and self.shared_mode and job.flow_type == 'browser_video_learning':
            flow = self.store.load(job.flow_id)
            if not flow.failed_node_ids:
                self._maybe_start_report(job)
            return
        if job.status != "completed" or not self.shared_mode or job.flow_type not in {"project_iteration", "new_project", "active_learning"}:
            # (2026-10-26 问题84c-2) failed 的 project_iteration job 必须放行到
            # 下方 failed 收尾分支：此前 failed job 在此被 gate 拦死，用户明确
            # 要求的最终 PDF 在 84h/84i/84j 三轮实机中全部丢失（1683 的
            # flow-failed→report 分支不可达）。failed 收尾分支只补报告不续轮。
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
        # (2026-10-25) route 切子 flow（active_learning/self_evolution）后 job.flow_id
        # 指向子 flow，report_decision 在 project_iteration 主 flow 上。优先从
        # suspended_flows 记录的主 flow 读取，保证用户要 PDF 时不因 flow 类型
        # 或路由值不同而丢失报告。
        parent_flow = None
        for susp in (job.suspended_flows or []):
            pfid = susp.get('parent_flow_id')
            if pfid:
                try:
                    parent_flow = self.store.load(pfid)
                except Exception:
                    parent_flow = None
                if parent_flow is not None:
                    break
        # (2026-10-25) report_decision 已由 LLM 判定 report_requested=true 时，
        # 即使 route 不是 complete/report（如 active_learning 表示还需继续检索），
        # 也要生成 PDF——用户明确要报告时不能因为路由值不同而丢报告。
        # 【问题79 浅停修复】continue_project 必须优先续轮（坚持性四性），
        # PDF 留到真正收敛（complete/report 或预算耗尽）再生成，禁止在中间
        # 轮用 PDF 把续轮短路掉（st82 实证：rd_requests=True 时 return 导致
        # round_plan 规划 3 个 flow 只执行 1 个）。
        try:
            rd = flow.node_outputs.get("report_decision") or {}
            if parent_flow is not None:
                rd = (parent_flow.node_outputs or {}).get("report_decision") or rd
            rd_sem = rd.get("semantic_output") if isinstance(rd.get("semantic_output"), dict) else None
            rd_requests = bool(rd_sem and rd_sem.get("report_requested") is True)
        except Exception:
            rd_requests = False
        # (2026-10-26 问题84c-2) failed 收尾优先：failed 的 project_iteration
        # job 不再续轮；若本 flow 的 report_decision 明确 report_requested=true
        # 则补出完整 PDF（诚实汇报失败），否则结束。此前 failed job 在 1573
        # gate 被拦死、1683 分支不可达 → 用户明确要的最终 PDF 三轮实机全丢。
        if job.status == 'failed':
            rd_sem_here = None
            try:
                rd_here = flow.node_outputs.get('report_decision') or {}
                rd_sem_here = rd_here.get('semantic_output') if isinstance(rd_here.get('semantic_output'), dict) else None
            except Exception:
                rd_sem_here = None
            if rd_sem_here and rd_sem_here.get('report_requested') is True:
                logger.info("cont-decision %s job-failed rd=true -> start report", job.job_id)
                self._maybe_start_report(job)
                return
            try:
                fflow = self.store.load(job.flow_id)
                frd = (fflow.node_outputs or {}).get('report_decision') or {}
                frd_sem = frd.get('semantic_output') if isinstance(frd.get('semantic_output'), dict) else None
                if frd_sem and frd_sem.get('report_requested') is True:
                    logger.info("cont-decision %s job-failed rd=true(flow) -> start report", job.job_id)
                    self._maybe_start_report(job)
                    return
            except Exception:
                pass
            logger.info("cont-decision %s job-failed rd not requested -> end", job.job_id)
            return
        if flow.selected_route in {"complete", "report"}:
            logger.info("cont-decision %s route=%s -> start report", job.job_id, flow.selected_route)
            self._maybe_start_report(job)
            return
        # (2026-10-29 SPEED_8c 续轮死循环根因) route=continue_project 时，
        # execute 禁自产 PDF（呈现层统一生成，project.py 1232 过滤），续轮目标
        # 若只剩"生成 PDF/报告"，任何一轮 execute 都无法关闭该缺口——只会重复
        # 执行直到 max_rounds/预算耗尽（实证：2fffaa 主轮 rd=True 后 route
        # continue_project → 续轮 35a820 又继续 execute 重复算，58 分钟空转）。
        # 确定性兜底（不依赖 LLM route）：LLM 已明确要 PDF（rd_requests）且
        # 本轮有真实业务产物（business_delta 或非系统文件）且续轮目标指向
        # 报告/PDF → 视为已收敛，直接生成 PDF 并停止续轮。
        if flow.selected_route == "continue_project":
            try:
                _ex = (flow.node_outputs or {}).get('execute') or {}
                _ex_sem = _ex.get('semantic_output') if isinstance(_ex.get('semantic_output'), dict) else {}
                _biz = bool(_ex_sem.get('business_delta')) or bool(_ex_sem.get('files')) or bool(_ex.get('files'))
                # (2026-10-30 SPEED_8c 第7轮) 收敛判据去词表化：此前依赖
                # continuation.next_goal 是否含"PDF/报告/汇报"字样（re.search），
                # LLM 未写这些词就继续续轮 → 每轮白跑 ~8min 主链才出 PDF。
                # 改为证据驱动：LLM 已明确要 PDF（report_requested=true）且本轮
                # execute 产出真实业务文件 → 本轮即最终轮，确定性收敛到 PDF。
                # rd=false 或无业务产物才继续续轮。
                if rd_requests and _biz:
                    logger.info("cont-decision %s rd=true+biz -> converge to report (evidence-driven, no keyword gate)", job.job_id)
                    self._maybe_start_report(job)
                    return
            except Exception:
                pass
        # 只对 continue_project 推进；active_learning / self_evolution 当下停一轮，
        # 等那一轮真正执行完再由本函数重新评估，避免无限嵌套叙事。
        if flow.selected_route != "continue_project":
            # v12（问题81-4 / 用户要求）：中间轮不生成 PDF——"不用每轮都发
            # pdf报告，最后运行完了发一个完整的就行"。区分两种情形：
            # ① 子 flow 结束但 job 仍在续轮（后续还有 continue_project 轮）→
            #    不生成 PDF，等最终收敛（预算耗尽/complete/report）再出完整报告；
            # ② job 已 completed（本 flow 是最后一个执行单元，不再续轮）且
            #    report_decision 明确 report_requested=true（用户要 PDF）→
            #    这就是最终轮，必须生成完整 PDF 交付，不能因为路由值非
            #    complete/report 而丢报告。
            if job.status in {'completed', 'failed'} and rd_requests:
                logger.info("cont-decision %s non-continue route=%s terminal+rd -> start report", job.job_id, flow.selected_route)
                self._maybe_start_report(job)
            return
        from partner.index.resource_catalog import related_jobs
        count = len(related_jobs(self.root,job.root_event_id))
        try:
            runtime = json.loads((self.root/'config/partner_config.json').read_text()).get('runtime') or {}
            max_rounds = max(1, min(50, int(runtime.get('project_iteration_max_rounds', 12))))
        except (OSError, ValueError, TypeError):
            max_rounds = 12
        from partner.runtime.request_budget import round_limit, expired
        max_rounds = round_limit(job.intent_contract, max_rounds)
        if count >= max_rounds or expired(job.intent_contract):
            # 达到本次请求预算后报告真实进度，不将预算耗尽视为目标达成。
            self._maybe_start_report(job)
            return
        import uuid
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        # (2026-10-27 84c-9) 幽灵复活根治：halt 时会在
        # state/event_flows/.halted_roots/<root_event_id> 写取消标记。续轮
        # 创建前检查——已取消的根任务链不得再续出新 flow（实证：flow 标
        # cancelled 后，已启动 flow 完成仍续出新 flow；DB job cancelled 只停
        # 当前 job，worker 空闲扫描会反复复活旧链占用槽位）。
        _halt_marker = self.root / 'state/event_flows/.halted_roots' / str(job.root_event_id or '')
        try:
            if _halt_marker.exists():
                logger.info("cont-decision %s root halted -> no resurrection", job.job_id)
                return
        except Exception:
            pass
        # 带上上一轮的具体下一步，避免 execute 陷入"探索环境"而非执行任务。
        next_question = ""
        next_candidates = []
        try:
            reflect = flow.node_outputs.get("reflect", {})
            route_out = flow.node_outputs.get("route", {})
            refl_sem = reflect.get("semantic_output", {}) if isinstance(reflect, dict) else {}
            route_sem = route_out.get("semantic_output", {}) if isinstance(route_out, dict) else {}
            next_question = str(refl_sem.get("next_question") or "")
            next_candidates = list(route_sem.get("next_event_candidates") or [])
        except Exception:
            pass
        # 强制注入"下一轮必须产物文件"——杜绝叙事迭代。
        followup = (next_candidates[0] if next_candidates else "") or next_question
        proposed = (flow.node_outputs.get('continuation') or {}).get('semantic_output') or {}
        if proposed.get('next_goal'):
            followup = proposed
        # (2026-10-25 问题83m) 收尾判定修正：continuation（LLM 四性收尾仲裁）
        # 优先于 route（下一轮方向建议）。st83n 实证：route.selected_route=
        # continue_project（建议继续做对照实验）与 continuation.next_goal=''
        # （用户要求收尾/目标已达成）矛盾时，旧逻辑因 followup 非空不判收尾，
        # 创建第2轮续轮 job；第2轮 failed 后 _maybe_continue_iteration 对
        # failed job 直接 return，导致"用户明确要的最终 PDF"永远丢失、消息
        # 却虚称"PDF 已生成"。修正：只要 continuation 未提出 next_goal 即视为
        # 最终收尾轮——启动 PDF 报告后结束，不再启用 route 的建议续轮。
        if not proposed.get('next_goal'):
            logger.info("cont-decision %s continuation-final (next_goal empty) -> start report", job.job_id)
            self._maybe_start_report(job)
            return
        # (2026-10-25 问题83m) 续轮 job 执行失败（event_flow_failed）时，若其
        # 父 flow 的 report_decision 明确要求 PDF 且用户请求要求最终报告，
        # 也应补出报告（诚实汇报失败），而不是静默丢失用户明确要求的交付物。
        # (2026-10-26 问题84c) 补强：job 存在双 flow（一空转 running 一 failed）
        # 时 job.flow_id 可能指向空转 flow，原分支读不到 report_decision →
        # PDF 丢失。因此同时检查"被评估的当前 flow"自身的 report_decision——
        # 当前 flow failed 且其 report_requested=true 时必启动 PDF，不依赖
        # job.flow_id 指向哪个 flow。
        if flow.status == 'failed' or job.status == 'failed':
            rd_sem_here = None
            try:
                rd_here = flow.node_outputs.get('report_decision') or {}
                rd_sem_here = rd_here.get('semantic_output') if isinstance(rd_here.get('semantic_output'), dict) else None
            except Exception:
                rd_sem_here = None
            if rd_sem_here and rd_sem_here.get('report_requested') is True:
                logger.info("cont-decision %s flow-failed rd=true -> start report", job.job_id)
                self._maybe_start_report(job)
                return
            try:
                fflow = self.store.load(job.flow_id)
                frd = (fflow.node_outputs or {}).get('report_decision') or {}
                frd_sem = frd.get('semantic_output') if isinstance(frd.get('semantic_output'), dict) else None
                if frd_sem and frd_sem.get('report_requested') is True:
                    self._maybe_start_report(job)
                    return
            except Exception:
                pass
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
        # (2026-10-28 问题17 根因修复) 幽灵续轮断链：cancel 一个 job 只置其
        # 状态，若本函数继续创建下一轮，cancel 的轮次会以"【继续迭代 · 第
        # N/12 轮】"重新入队（SPEED_6 实测：第4轮被 cancel 后又冒出第5轮）。
        # 因此创建下一轮前必须检查：同一 root_event_id 链上已有 cancelled
        # 标记（用户/系统清理过这条任务链）→ 立即断链，不再续轮，并补出
        # 最终报告（如有 report_decision）。
        try:
            from partner.index.job_repository import connect_existing
            _jrepo = connect_existing(self.root)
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
            # 有 report_decision 明确要 PDF 时仍补出最终报告（诚实收尾）。
            _rd = (flow.node_outputs.get('report_decision') or {}).get('semantic_output') or {}
            if _rd.get('report_requested') is True:
                self._maybe_start_report(job)
            return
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


def run_instance_event_worker(workspace: str, instance_id: str) -> None:
    asyncio.run(EventWorker(workspace, instance_id).run_forever())
