"""EventWorker mixin: worker_lifecycle (split 2026-12-10).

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


class LifecycleMixin:
    """EventWorker methods for worker_lifecycle."""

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
        # Deterministic entry flows (CUA / guard direct reply) were pre-registered
        # by /api/turn; they skip the entry-decision model and run their real flow.
        entry_flow = str(contract.get("entry_flow") or "").strip().lower()
        if entry_flow in {"direct_answer", "computer_use"} or contract.get("entry_done"):
            target = entry_flow if entry_flow in {"direct_answer", "computer_use"} else "direct_answer"
            if str(getattr(job, "flow_type", "") or "") != target:
                LifecycleMixin._apply_entry_flow_switch(
                    self, job, {"flow": target, "reply": str(contract.get("entry_reply") or ""),
                                "complete": True})
            contract = dict(contract)
            contract.pop("entry", None)
            contract["entry_flow"] = target
            contract["entry_done"] = True
            contract.setdefault("precomputed_plan", [str(job.request or "")[:800] or "执行用户请求"])
            job.intent_contract = contract
            if target == "direct_answer":
                job.route = str(contract.get("entry_route") or "direct_answer")
            elif not job.route:
                job.route = target
            try:
                self._save_job(job)
            except Exception:  # noqa: BLE001
                logger.debug("entry deterministic save skipped for %s", job.job_id, exc_info=True)
            return False
        from partner.runtime.entry_decision import decide_turn
        try:
            decision = decide_turn(
                workspace=str(self.root),
                text=str(job.request or ""),
                messages=list(contract.get("recent_messages") or []),
                provider=str(contract.get("entry_provider") or ""),
                has_attachments=bool(getattr(job, "attachments", None) or contract.get("attachment_excerpt")),
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the bounded flow
            logger.warning("entry decision failed for %s: %s", job.job_id, exc)
            decision = {"mode": "project_iteration", "reply": "", "plan": []}
        if str(decision.get("mode")) == "direct_answer" and str(decision.get("reply") or "").strip():
            # U1/U2: direct answers are a real direct_answer flow too.  Switch
            # the pre-created flow and hand the single pre-registered reply to
            # it; never complete the Job or finish the bubble from turn.py.
            reply = str(decision.get("reply") or "").strip()
            if str(getattr(job, "flow_type", "") or "") != "direct_answer":
                LifecycleMixin._apply_entry_flow_switch(
                    self, job, {"flow": "direct_answer", "reply": reply, "complete": True})
            contract = dict(contract)
            contract["profile"] = "quick"
            _constraints = contract.get("execution_constraints")
            _constraints = dict(_constraints) if isinstance(_constraints, dict) else {}
            _constraints.setdefault("evolution_cycle", False)
            _constraints["profile"] = "quick"
            contract["execution_constraints"] = _constraints
            contract["entry_flow"] = "direct_answer"
            contract["entry_done"] = True
            contract["entry_reply"] = reply
            contract.pop("entry", None)
            contract.setdefault("precomputed_plan", [str(job.request or "")[:800] or "直接回答"])
            job.intent_contract = contract
            job.route = "direct_answer"
            try:
                self._save_job(job)
            except Exception:  # noqa: BLE001
                logger.debug("entry decision save skipped for %s", job.job_id, exc_info=True)
            return False
        contract = dict(contract)
        contract.pop("entry", None)
        _switch = getattr(self, "_apply_entry_flow_switch", None)
        if callable(_switch):
            _switch(job, decision)
        profile = str(decision.get("profile") or "").strip().lower()
        if profile not in ("quick", "deep"):
            profile = "deep"
        if str(getattr(job, "flow_type", "") or "") == "quick_action":
            # The short flow was chosen at submit time by the deterministic
            # classifier; the decision must not upgrade it to the deep profile.
            profile = "quick"
        _canary_profile = str(os.environ.get("PARTNER_CANARY_FORCE_PROFILE") or "").strip().lower()
        if _canary_profile in {"quick", "deep"}:
            # Canary-only instrumentation (set by the A/B canary subprocess).
            profile = _canary_profile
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

    def _apply_entry_flow_switch(self, job: JobRecord, decision: dict[str, Any]) -> bool:
        """Switch the pre-created flow when the semantic entry decision disagrees.

        The service pre-creates a flow for fast submission; the executor's single
        entry-decision model call may refine it (e.g. quick local listing vs
        research_brief over local papers).  The old flow is cancelled and the new
        one starts from the same root event, so the Job keeps one identity and
        the contract/plan are written afterwards.
        """

        if str(os.environ.get("PARTNER_CANARY_DISABLE_FLOW_SWITCH") or "").strip().lower() in {
                "1", "true", "yes"}:
            # Canary instrumentation: keep the pre-selected scenario flow stable.
            return False
        target = str((decision or {}).get("flow") or "").strip().lower()
        if target not in {"direct_answer", "computer_use", "quick_action", "research_brief",
                          "project_iteration"}:
            return False
        if target == str(getattr(job, "flow_type", "") or ""):
            return False
        store = getattr(self, "store", None)
        flows = getattr(self, "flows", None)
        root = getattr(self, "root", None)
        if store is None or flows is None or root is None:
            return False
        try:
            from partner.event_fabric import (EventFlowController, EventFlowStore,
                                              build_catalog)
        except Exception:  # noqa: BLE001
            return False
        try:
            old = store.load(job.flow_id)
            definition = flows.get(target)
            catalog = build_catalog(workspace=str(root))
            controller = EventFlowController(store)
            new_state = controller.start(
                definition,
                catalog_version=catalog.version,
                builtin_catalog_version=catalog.builtin_version,
                task_id=job.job_id,
                project_id=str(getattr(job, "project_id", "") or ""),
                instance_id=str(getattr(self, "instance_id", "") or ""),
                run_context=dict(old.run_context or {}),
            )
            new_state.root_event_id = old.root_event_id
            new_state.run_context = {**dict(old.run_context or {}),
                                     "entry_flow_switch": {
                                         "from": old.flow_type, "to": target,
                                         "from_flow_id": old.flow_id,
                                         "at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
                                     }}
            if str((decision or {}).get("reply") or "").strip():
                new_state.run_context["entry_reply"] = str(decision.get("reply") or "")
            store.save(new_state)
            old.status = "cancelled"
            old.run_context = {**dict(old.run_context or {}),
                               "superseded_by": new_state.flow_id}
            store.save(old)
            job.flow_id = new_state.flow_id
            job.flow_type = target
            job.flow_version = new_state.definition_version
            metadata = dict(getattr(job, "metadata", {}) or {})
            metadata["entry_flow_switch"] = {"from": old.flow_type, "to": target,
                                              "from_flow_id": old.flow_id,
                                              "to_flow_id": new_state.flow_id}
            job.metadata = metadata
            try:
                bridge = getattr(self, "_task_graph_bridge", None)
                if callable(bridge):
                    bridge().seed(job)
            except Exception:  # noqa: BLE001 - projection refresh is best-effort
                logger.debug("task graph reseed after flow switch skipped", exc_info=True)
            logger.info("entry flow switch %s: %s -> %s", job.job_id, old.flow_type, target)
            return True
        except Exception:  # noqa: BLE001 - keep the pre-created flow on any error
            logger.exception("entry flow switch failed for %s", job.job_id)
            return False

    def _materialize_entry_reply(self, job: JobRecord) -> None:
        """Persist the direct/CUA flow answer and CUA trace onto the Job.

        The bubble can also read the flow state directly; this keeps the Job
        record/API complete once the real flow reaches its terminal state.
        """
        flow_type = str(getattr(job, "flow_type", "") or "")
        if flow_type not in {"direct_answer", "computer_use"}:
            return
        contract = job.intent_contract if isinstance(job.intent_contract, dict) else {}
        metadata = dict(job.metadata or {})
        reply = str(contract.get("entry_reply") or "").strip()
        cua = metadata.get("cua") if isinstance(metadata.get("cua"), dict) else None
        try:
            store = getattr(self, "store", None)
            flow_id = str(getattr(job, "flow_id", "") or "")
            if store is not None and flow_id:
                flow = store.load(flow_id)
                outputs = dict(flow.node_outputs or {})
                cua_row = outputs.get("computer_use") if isinstance(outputs.get("computer_use"), dict) else {}
                if not reply:
                    for key in ("compose", "answer", "computer_use"):
                        row = outputs.get(key)
                        if not isinstance(row, dict):
                            continue
                        reply = str(row.get("message") or row.get("answer") or row.get("text") or "").strip()
                        if reply:
                            break
                if cua_row:
                    actions = cua_row.get("actions") if isinstance(cua_row.get("actions"), list) else []
                    cua = cua_row.get("cua") if isinstance(cua_row.get("cua"), dict) else {
                        "session_id": str(cua_row.get("session_id") or ""), "actions": actions}
        except Exception:  # noqa: BLE001 - metadata projection must not break terminalization
            logger.debug("entry reply materialization skipped for %s", job.job_id, exc_info=True)
        if reply:
            metadata["turn_reply"] = reply
            metadata["turn_mode"] = flow_type
        if cua:
            metadata["cua"] = cua
        if contract.get("entry_route"):
            job.route = str(contract.get("entry_route"))
        job.metadata = metadata
        try:
            self._save_job(job)
        except Exception:  # noqa: BLE001
            logger.debug("entry reply save skipped for %s", job.job_id, exc_info=True)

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
                        self._materialize_entry_reply(job)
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
                    self._materialize_entry_reply(job)
                    self._write_terminal_trace(job)
                except Exception:
                    pass
                return

