"""Bounded executor for one ready semantic Event checkpoint."""
from __future__ import annotations

from dataclasses import dataclass
from inspect import isawaitable, iscoroutinefunction
from typing import Any
import asyncio
import hashlib
import json
import os

from .catalog import EventCatalog
from .flows import EventFlowController, EventFlowDefinition, EventFlowState
from .ledger import EventLedger
from .models import EventSummary


@dataclass
class EventRunResult:
    flow_state: EventFlowState
    node_id: str
    event_id: str
    output: dict[str, Any]


class EventFlowRunner:
    """Execute one node; callers own scheduling and resource admission."""

    def __init__(self, *, catalog: EventCatalog, ledger: EventLedger,
                 controller: EventFlowController):
        self.catalog = catalog
        self.ledger = ledger
        self.controller = controller

    async def run_ready_node(self, state: EventFlowState,
                             definition: EventFlowDefinition, node_id: str,
                             ctx: Any, initial: dict[str, Any] | None = None) -> EventRunResult:
        node = definition.node(node_id)
        event_definition = self.catalog.get(node.event_type)
        if event_definition is None:
            raise KeyError(f"Event missing from pinned catalog: {node.event_type}")
        upstream = {dependency: state.node_outputs.get(dependency, {})
                    for dependency in node.depends_on}
        previous = upstream.get(node.depends_on[-1], {}) if node.depends_on else {}
        params = {**dict(initial or {}), **dict(node.parameters),
                  "upstream": upstream, "previous": previous,
                  "flow_outputs": dict(state.node_outputs),
                  "previous_semantic": (previous.get("semantic_output", {})
                                        if isinstance(previous, dict) else {}),
                  "flow_event_ids": dict(state.node_event_ids),
                  "flow_id": state.flow_id,
                  "node_id": node.node_id, "project_id": state.project_id,
                  "instance_id": state.instance_id}
        params["run_context"] = dict(state.run_context)
        for key, value in state.run_context.items():
            params.setdefault(key, value)
        # A dynamic project iteration freezes its design as the first Event.
        # Bind that immutable output into every later Event's contract without
        # allowing one Event handler to invoke or mutate another Event.
        if state.flow_type == 'project_cycle_round' and node_id not in {'design', 'design_critic'}:
            blueprint = (((state.node_outputs.get('design_critic') or {}).get('semantic_output'))
                         or ((state.node_outputs.get('design') or {}).get('semantic_output') or {}))
            if blueprint:
                contract = dict(params.get('intent_contract') or {})
                contract['round_blueprint'] = blueprint
                contract['round_number'] = blueprint.get('round_number', contract.get('round_number'))
                refs = list(blueprint.get('learning_handoff_refs') or [])
                if refs:
                    job_id = str(getattr(state, 'job_id', '') or state.task_id or '')
                    in_job = [r for r in refs if job_id and job_id in str(r)]
                    chosen = (in_job or refs)[0]
                    contract['learning_handoff_path'] = chosen
                    contract['learning_handoff_refs'] = refs
                params['intent_contract'] = contract
        resuming_wait = bool(state.current_event_id and state.waiting_task_id)
        if resuming_wait:
            event = self.ledger.get_event_history(state.current_event_id)
            from .models import EventEnvelope
            event = EventEnvelope(**{k:v for k,v in event.items() if k in EventEnvelope.__dataclass_fields__})
        else:
            event = self.ledger.create(
                node.event_type, event_definition.series,
                root_event_id=state.root_event_id, correlation_id=state.task_id,
                project_id=state.project_id, job_id=state.task_id,
                instance_id=state.instance_id, catalog_version=state.catalog_version,
                flow_id=state.flow_id, flow_type=state.flow_type,
                node_id=node.node_id, branch_id=node.branch_id,
                concurrency_key=node.concurrency_key or f"project:{state.project_id}",
                run_mode=str(state.run_context.get("run_mode") or "normal"),
                benchmark_run_id=str(state.run_context.get("benchmark_run_id") or ""),
                benchmark_protocol_id=str(state.run_context.get("benchmark_protocol_id") or ""),
                benchmark_arm_id=str(state.run_context.get("benchmark_arm_id") or ""),
                checkpoint_policy_ref=str(state.run_context.get("checkpoint_policy_ref") or ""),
                evaluation_visibility=str(state.run_context.get("evaluation_visibility") or ""),
                payload={"flow_node": True, "definition_version": definition.version},
            )
        params["event_id"] = event.event_id
        from partner.kernel import ports as _kernel_ports

        trace = _kernel_ports.event_run_log(self.ledger.root, state.task_id)
        def write_trace(method: str, **values: Any) -> None:
            try:
                getattr(trace, method)(**values)
            except Exception:
                # Observability is a projection and can never change business execution.
                pass
        write_trace("flow_plan", flow_id=state.flow_id, definition=definition,
                    reason="event_runtime_definition")
        input_hash = "sha256:" + hashlib.sha256(json.dumps(
            params, ensure_ascii=False, sort_keys=True, default=str,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        state.current_event_id = event.event_id
        state.node_event_ids[node.node_id] = event.event_id
        self.controller.store.save(state)
        self.ledger.transition(event, "running")
        import time
        from datetime import datetime, timezone
        started_wall = datetime.now(timezone.utc).isoformat()
        started_clock = time.perf_counter()
        attempt = int(state.node_retry_counts.get(node_id, 0)) + 1
        if not resuming_wait:
            write_trace("event", phase="started", flow_id=state.flow_id,
                        flow_type=state.flow_type, node_id=node.node_id,
                        event_id=event.event_id, event_type=node.event_type,
                        inputs=params, status="running", attempt=attempt)
        event_timeout = max(1, int(event_definition.timeout_seconds))
        # (2026-10-19) 300s 默认超时对本地 27B 推理频繁误杀（01 实测 Event
        # exceeded 300s 失败）。原 900s 放大靠 backend/adapter 名含 'ollama'
        # 判断，但实际 backend 名是 hermes/direct（端点才指向 ollama），
        # 放大从不触发。改为：LLM 事件无条件放大到 900s，深度场景进一步
        # 以 PARTNER_OLLAMA_DEEP_TIMEOUT_SEC（默认 1500s）为准——本地 27B
        # 单次调用 5-10min、plan 等多 LLM 调用事件合计可超 900s，写死 900
        # 会让 event_worker 看门狗（1500s）形同虚设、事件被 runner 先熔断。
        if getattr(event_definition, 'execution_method', '') == 'llm':
            # (2026-10-28 提速) qwen 云 API（direct backend）单次调用 2-3s，
            # 深度节点（judge/publish_gate/narrative）也在 60-120s 内完成。
            # 原 DEEP 默认 1500s 让 LLM 事件看门狗最长等 25+ 分钟才判失败
            # （"停滞等待"根源）。对云 API 把深度超时收到 300s：超时 5 分钟
            # 即失败并快速重试，不再 26 分钟干等。本地 ollama 场景可经
            # PARTNER_OLLAMA_DEEP_TIMEOUT_SEC 显式调大（config 一处切换）。
            try:
                _deep_env = int(float(os.environ.get("PARTNER_OLLAMA_DEEP_TIMEOUT_SEC", "300")))
            except Exception:
                _deep_env = 300
            event_timeout = max(event_timeout, 300, _deep_env)
        job_deadline = float(getattr(ctx, "job_deadline_epoch", 0) or 0)
        if job_deadline:
            event_timeout = max(1, min(event_timeout, int(max(1, job_deadline - time.time()))))
        if hasattr(ctx, "__dict__"):
            # Expose the current Event identity to handlers so a slow handler
            # that finishes after its awaiting task was cancelled can still
            # persist a durable result receipt (2026-12-16; see cua_run).
            ctx.event_id = event.event_id
            ctx.node_id = node.node_id
            ctx.event_type = node.event_type
            ctx.event_deadline = time.monotonic() + event_timeout
            # (2026-10-24 问题62) 事件超时可取消标志：超时后 runner 置位，
            # handler 内的下一次 call_model 读到即抛 TimeoutError 快速退出线程，
            # 释放 gate / HTTP 连接，消灭"超时后线程仍跑（zombie holder）"。
            ctx.event_cancelled = False
        try:
            if iscoroutinefunction(event_definition.handler):
                invocation = event_definition.handler(ctx, params)
            else:
                invocation = asyncio.to_thread(event_definition.handler, ctx, params)
            value = await asyncio.wait_for(
                invocation, timeout=event_timeout)
            if isawaitable(value):
                value = await value
            output = dict(value or {})
        except asyncio.TimeoutError:
            # (2026-10-24 问题62) 置可取消标志：让 handler 内仍在跑的
            # call_model 立即失败退出线程（而非挂到 HTTP 超时 2400s），
            # 尽快释放 gate 与 ollama 连接。
            if hasattr(ctx, "__dict__"):
                ctx.event_cancelled = True
            output = {
                "ok": False, "status": "failed",
                "error": f"Event exceeded {event_timeout}s effective timeout",
                "failure_class": "runtime",
                "mechanism": f"event_timeout/{node.event_type}",
            }
            # (2026-10-18) asyncio.to_thread 的 handler 线程无法从外部中断：
            # wait_for 超时只取消外层 task，线程里的调用（尤其长 IO）可能仍在跑，
            # 阻塞执行器线程。记录悬挂警告供观测；handler 内 call_model 已带
            # event_deadline 检查、HTTP 调用带 timeout，悬挂窗口受控。
            import warnings as _w
            _w.warn(f"event {node.event_type} timed out after {event_timeout}s; "
                    f"handler thread may still be running (not cancellable)",
                    RuntimeWarning, stacklevel=2)
            if event_definition.max_attempts > 1:
                # Segmented-retry Events (e.g. autoevolution.track_regression:
                # a bounded 300s polling window that resumes from persisted
                # track_state.json) must be re-dispatched on a window timeout
                # instead of dying as a terminal failure.  max_attempts bounds
                # the total retry budget, and idempotency makes resumption safe.
                output["retryable"] = True
        except Exception as exc:
            import traceback as _tb
            output = {"ok": False, "status": "failed",
                      "error": f"{type(exc).__name__}: {exc}",
                      "failure_class": "event_handler",
                      "mechanism": f"event/{node.event_type}",
                      "traceback": _tb.format_exc(limit=12)[-2000:]}
        # Public, secret-free receipt for every successful or failed LLM Event.
        # token_usage is redacted in user-facing traces, so provider/model
        # identity needs its own audit field. Token COUNTS are not content:
        # they are included so token_aggregate / audit can reconcile real
        # consumption without leaking the prompt or completion text.
        if event_definition.execution_method == "llm":
            receipt = dict(getattr(getattr(ctx, "adapter", None),
                                   "last_usage", {}) or {})
            if receipt:
                allowed = {key: receipt.get(key) for key in (
                    "call_id", "provider", "model", "purpose", "status",
                    "http_status", "elapsed_ms", "finish_reason",
                    "thinking_requested",
                    "prompt_tokens", "completion_tokens", "total_tokens"
                ) if receipt.get(key) is not None}
                if allowed:
                    output["model_call_receipt"] = allowed
        if output.get("status") == "waiting":
            import time
            state.waiting_task_id = str(output.get("background_task_id") or "")
            state.next_check_at = time.time() + 5
            self.controller.store.save(state)
            write_trace("event", phase="waiting", flow_id=state.flow_id,
                        flow_type=state.flow_type, node_id=node.node_id,
                        event_id=event.event_id, event_type=node.event_type,
                        outputs=output, status="waiting",
                        duration_ms=(time.perf_counter() - started_clock) * 1000.0,
                        attempt=attempt)
            return EventRunResult(state, node_id, event.event_id, output)
        state.waiting_task_id = ""
        state.next_check_at = 0.0
        terminal = "completed" if output.get("ok") else "failed"
        files = [str(value) for value in output.get("files") or []]
        try:
            from pathlib import Path
            from partner.kernel import storage as _storage
            artifacts = _storage.artifact_repository(self.ledger.root)
            for file_path in files:
                path = Path(file_path)
                if not path.is_file() or artifacts.by_path(str(path)):
                    continue
                suffix = path.suffix.lower()
                kind = ("report_pdf" if suffix == ".pdf" else
                        "figure" if suffix in {".png", ".jpg", ".jpeg", ".svg", ".webp"} else
                        "report_markdown" if suffix == ".md" else "event_artifact")
                artifacts.register(
                    path=str(path), kind=kind, purpose=node.event_type,
                    job_id=state.task_id, flow_id=state.flow_id,
                    producer_event=event.event_id,
                    media_type=("application/pdf" if suffix == ".pdf" else ""),
                )
        except Exception:
            # Artifact discovery is a read projection; the Event result remains
            # authoritative and must not be changed by an index outage.
            pass
        semantic = output.get("semantic_output")
        if not isinstance(semantic, dict):
            semantic = {key: value for key, value in output.items()
                        if key not in {"model_output", "content"}}
        else:
            semantic = dict(semantic)
            if output.get("model_call_receipt"):
                semantic.setdefault("model_call_receipt", output["model_call_receipt"])
        summary = EventSummary(
            event_id=event.event_id, status=terminal,
            headline=str(output.get("summary") or output.get("error") or node.event_type)[:500],
            outcome=str(output.get("outcome") or output.get("summary") or "")[:2000],
            evidence_refs=[str(value) for value in output.get("evidence_refs") or files],
            artifacts=[{"path": value} for value in files],
            metrics=dict(output.get("metrics") or {}),
            failure_class=str(output.get("failure_class") or ""),
            mechanism=str(output.get("mechanism") or ""),
            business_delta=bool(output.get("business_delta")),
            learning_delta=bool(output.get("learning_delta")),
            evolution_delta=bool(output.get("evolution_delta")),
            production_effective=bool(output.get("production_effective")),
            requires_human=bool(output.get("requires_human")),
            next_event_candidates=list(output.get("next_event_candidates") or []),
            notification_kind=str(output.get("notification_kind") or "routine"),
            semantic_output=semantic, token_usage=dict(output.get("token_usage") or {}),
            started_at=started_wall,
            finished_at=datetime.now(timezone.utc).isoformat(),
            duration_ms=(time.perf_counter() - started_clock) * 1000.0,
            input_hash=input_hash,
            output_hash="sha256:" + hashlib.sha256(json.dumps(
                output, ensure_ascii=False, sort_keys=True, default=str,
                separators=(",", ":")).encode("utf-8")).hexdigest(),
        )
        self.ledger.complete(event, summary)
        recoverable = (terminal == 'failed' and event_definition.idempotent
            and event_definition.execution_method == 'llm'
            and any(x in str(output.get('error', '')).lower() for x in ('timeout','timed out','http 429','empty result','output truncated')))
        retry_count = state.node_retry_counts.get(node_id, 0)
        local_retry = terminal == 'failed' and event_definition.idempotent and output.get('retryable') is True
        retry_budget = 2 if recoverable else max(0,event_definition.max_attempts-1)
        if (recoverable or local_retry) and retry_count < retry_budget:
            import time
            state.node_retry_counts[node_id] = retry_count + 1
            state.next_check_at = time.time() + 15 * (retry_count + 1)
            state.current_event_id = ''
            self.controller.store.save(state)
            write_trace("event", phase="retry_scheduled", flow_id=state.flow_id,
                        flow_type=state.flow_type, node_id=node.node_id,
                        event_id=event.event_id, event_type=node.event_type,
                        outputs=output, status="waiting",
                        duration_ms=summary.duration_ms, attempt=attempt)
            return EventRunResult(state, node_id, event.event_id,
                {**output, 'status':'waiting', 'retry_scheduled':True})
        state.node_outputs[node.node_id] = output
        state = self.controller.mark_terminal(
            state, definition, node.node_id, event_id=event.event_id,
            summary=summary.to_dict())
        state = self._maybe_orchestrate(
            state, definition, node.node_id, terminal, ctx,
            event_id=event.event_id)
        state.current_event_id = ""
        self.controller.store.save(state)
        write_trace("event", phase="finished", flow_id=state.flow_id,
                    flow_type=state.flow_type, node_id=node.node_id,
                    event_id=event.event_id, event_type=node.event_type,
                    outputs=output, status=terminal,
                    duration_ms=summary.duration_ms, attempt=attempt)
        return EventRunResult(state, node.node_id, event.event_id, output)

    def _maybe_orchestrate(self, state: EventFlowState,                           definition: EventFlowDefinition, node_id: str,
                           terminal: str, ctx: Any, *, event_id: str = "") -> EventFlowState:
        """Soft-orchestration runtime hook.

        For soft_orchestrated flows only: at most two runtime evaluations
        (first completed node, plus any node failure), the LLM decides
        keep / adjust / switch / redesign against the shared Event pool
        whitelist.  Decisions are applied deterministically through
        controller.apply_orchestration and recorded in orchestration_history.
        Any assess or validation failure falls back to the static baseline.
        """
        from .flows import _now
        if not getattr(definition, "soft_orchestrated", False):
            return state
        if state.orchestration_attempts >= 2:
            return state
        triggered = (terminal == "failed")
        # (2026-10-28 提速) 原逻辑在第一个节点完成时也强制评估一次（每 flow 至多
        # 2 次 LLM 调用、每次 1-3 分钟），但软编排从未带来可观察收益（历史无任何
        # keep/adjust/switch 生效记录）。改为仅节点失败时评估，把每轮省下的一次
        # LLM 调用留给真正执行，超时风险也随评估次数减半而降低。
        if not triggered:
            return state
        from partner.kernel.ports import event_orchestration_assess as orchestration_assess
        from partner.kernel.ports import flow_registry as build_flow_registry
        whitelist: list[dict[str, str]] = []
        try:
            names = self.catalog.names() if self.catalog else []
            whitelist = []
            for name in names:
                spec = self.catalog.get(name)
                if spec is None:
                    continue
                whitelist.append({"event_type": str(getattr(spec, "name", "") or ""),
                                  "description": str(getattr(spec, "description", "") or "")[:120]})
        except Exception:
            pass
        nodes_payload = []
        for node in definition.nodes:
            if node.node_id in state.completed_node_ids:
                status = "completed"
            elif node.node_id in state.failed_node_ids:
                status = "failed"
            elif node.node_id in state.ready_node_ids:
                status = "ready"
            else:
                status = "pending"
            nodes_payload.append({"node_id": node.node_id,
                                  "event_type": node.event_type, "status": status})
        finished: dict[str, dict[str, str]] = {}
        for nid, row in (state.node_outputs or {}).items():
            if isinstance(row, dict):
                finished[str(nid)] = {"status": str(row.get("status") or ""),
                                      "summary": str(row.get("summary") or "")[:200]}
        goal = str((state.run_context or {}).get("goal")
                   or (state.run_context or {}).get("original_request") or "")
        params = {
            "goal": goal, "flow_name": definition.name, "flow_version": definition.version,
            "nodes": nodes_payload, "finished_summaries": finished, "whitelist": whitelist,
        }
        result: dict[str, Any] = {}
        try:
            result = orchestration_assess(ctx, params)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "semantic_output": {"action": "keep",
                       "reason": f"assess raised {type(exc).__name__}: {exc}"}}
        decision = (result.get("semantic_output") or {}) if isinstance(result, dict) else {}
        if not isinstance(decision, dict):
            decision = {"action": "keep", "reason": "malformed decision"}
        action = str(decision.get("action") or "keep")
        if action not in {"keep", "adjust", "switch", "redesign"}:
            action = "keep"
        history_row = {"at": _now(), "node_id": node_id, "terminal": terminal,
                       "action": action, "reason": str(decision.get("reason") or "")[:300]}
        proposed: EventFlowDefinition | None = None
        applied = False
        try:
            if action == "switch":
                target = str(decision.get("target_flow") or "")
                if target:
                    proposed = build_flow_registry().get(target)
            elif action in {"adjust", "redesign"}:
                sequence = decision.get("proposed_sequence") or []
                if sequence:
                    proposed = EventFlowDefinition.build_from_sequence(
                        definition.name, f"{definition.version}.o", list(sequence),
                        description=f"orchestrated {action} of {definition.name}",
                        soft_orchestrated=True)
            if proposed is not None:
                changed = (proposed.name != definition.name) or (
                    proposed.nodes != definition.nodes)
                if changed:
                    state = self.controller.apply_orchestration(
                        state, definition, proposed,
                        evidence_event_id=event_id,
                        reason=f"orchestration:{action}",
                        decision=decision)
                    applied = True
                    # Durable materialisation: a runtime-orchestrated graph is
                    # written under state/event_flows/orchestrated/ so a later
                    # job or a restarted worker can reuse it instead of losing
                    # the LLM's design when the process exits.
                    try:
                        self.controller.store.persist_orchestrated(proposed)
                    except Exception as _pe:  # noqa: BLE001
                        history_row["persist_error"] = f"{type(_pe).__name__}: {_pe}"
        except Exception as exc:  # noqa: BLE001
            history_row["error"] = f"{type(exc).__name__}: {exc}"
        history_row["applied"] = applied
        state.orchestration_attempts += 1
        state.orchestration_history.append(history_row)
        return state

