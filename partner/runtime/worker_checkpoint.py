"""EventWorker mixin: worker_checkpoint (split 2026-12-10).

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


def read_cua_turn_receipt(root: str | Path, job_id: str, event_id: str) -> dict[str, Any] | None:
    """Read the durable CUA turn receipt written by a handler thread.

    Returns the output dict only when it belongs to this Event (or carries no
    event id); a receipt from an older replay is ignored.
    """
    job = str(job_id or "").strip()
    if not job:
        return None
    path = Path(root) / "state" / "cua" / "turn_results" / f"{job}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    recorded = str(payload.get("event_id") or "")
    if recorded and event_id and recorded != event_id:
        return None
    output = payload.get("output")
    return dict(output) if isinstance(output, dict) and output else None


def _settle_recovered_output(worker: Any, job: JobRecord, state: Any, definition: Any,
                             node_id: str, event_id: str, output: dict[str, Any],
                             *, source: str) -> None:
    """Mark an interrupted Event terminal from an already-produced output."""
    ok = bool(output.get("ok", output.get("status") == "completed"))
    terminal = "completed" if ok else "failed"
    answer = str(output.get("answer") or output.get("summary") or "").strip()
    headline = str(output.get("summary") or answer or (
        "已按已有输出落账（完成）" if ok else "已按已有输出落账（失败）"))[:500]
    outcome = str(answer or output.get("outcome") or headline)[:2000]
    refs = [str(x) for x in (output.get("evidence_refs") or []) if str(x)]
    files = [str(x) for x in (output.get("files") or []) if str(x)]
    summary = EventSummary(
        event_id=event_id, status=terminal, headline=headline, outcome=outcome,
        semantic_output=output, notification_kind="routine", evidence_refs=refs,
        artifacts=[{"path": x, "kind": "artifact"} for x in files],
        output_hash=hashlib.sha256(json.dumps(
            output, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest(),
    )
    worker.ledger.complete(event_id, summary)
    projected = dict(output)
    projected.setdefault("ok", ok)
    projected.setdefault("status", terminal)
    projected.setdefault("summary", headline)
    state.node_outputs[node_id] = projected
    worker.controller.mark_terminal(
        state, definition, node_id, event_id=event_id, summary=summary.to_dict())
    state.current_event_id = ""
    worker.store.save(state)
    logger.warning(
        "recovery: settled interrupted event from %s without replay (job=%s event=%s node=%s status=%s)",
        source, getattr(job, "job_id", ""), event_id, node_id, terminal,
    )


class CheckpointMixin:
    """EventWorker methods for worker_checkpoint."""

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
                logger.info(
                    "recovery: settled interrupted event from ledger summary (job=%s event=%s node=%s status=%s)",
                    job.job_id, event_id, node_id, summary.get("status"),
                )
                return True
            # (2026-12-16) Output already recorded in Flow state (e.g. result
            # was persisted before cancellation): settle success instead of
            # cancelling and replaying a non-idempotent Event.
            existing = (state.node_outputs or {}).get(node_id) if isinstance(state.node_outputs, dict) else None
            if node_id in state.ready_node_ids and isinstance(existing, dict) and existing:
                _settle_recovered_output(self, job, state, definition, node_id, event_id,
                                         dict(existing), source="flow node_outputs")
                return True
            if node_id in state.ready_node_ids:
                node = definition.node(node_id); spec = self.catalog.get(node.event_type)
                # (2026-12-16) A slow CUA handler thread may finish after its
                # awaiting task was cancelled; it persists a durable receipt.
                # Settle the Event from that real result instead of treating it
                # as interrupted (or replaying desktop actions).
                if node.event_type == "computer_use.run":
                    receipt = read_cua_turn_receipt(self.root, job.job_id, event_id)
                    if receipt is not None:
                        _settle_recovered_output(self, job, state, definition, node_id,
                                                 event_id, receipt,
                                                 source="CUA turn receipt")
                        return True
                if spec is not None and not spec.idempotent:
                    blocked = EventSummary(
                        event_id=event_id, status="blocked",
                        headline="非幂等 Event 在进程中断后需要核验",
                        outcome="运行时没有重放可能已发生的外部副作用。",
                        failure_class="runtime", mechanism="recovery/non_idempotent_unknown",
                        requires_human=True, notification_kind="blocker",
                    )
                    logger.warning(
                        "recovery: non-idempotent event interrupted; marking blocked for human verification "
                        "(job=%s event=%s node=%s event_type=%s); no automatic replay",
                        job.job_id, event_id, node_id, node.event_type,
                    )
                    self.ledger.complete(event_id, blocked)
                    self.controller.mark_terminal(
                        state, definition, node_id, event_id=event_id,
                        summary=blocked.to_dict())
                    state.current_event_id = ""; self.store.save(state)
                    return True
            if event and not summary:
                logger.warning(
                    "recovery: cancelling interrupted idempotent event for replay "
                    "(job=%s event=%s node=%s event_type=%s reason=no terminal summary/receipt)",
                    job.job_id, event_id, node_id, str(event.get("event_type") or ""),
                )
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

