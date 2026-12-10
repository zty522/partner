"""Composition root: bind real providers into the kernel ports.

The kernel may not import capability/product/flows layers.  This module is the
only place that knows both sides: it imports the implementations and binds them
into ``partner.kernel.ports`` (and the storage providers into
``partner.kernel.storage``).  It is imported lazily by the kernel the first time
a port is used, and eagerly by the web app / runtime entry points.

Adding a new capability for the kernel:
1. define the semantic helper in ``partner/kernel/ports.py``;
2. bind the real implementation here;
3. tests can replace it with ``ports.bind(name, fake)``.
"""

from __future__ import annotations

from typing import Any

from partner.kernel import ports, storage

_INSTALLED = False


def _optional_adapters() -> "dict[str, Any]":
    """Discover optional third-party adapters; never imported by adapters themselves."""
    out: dict[str, Any] = {}
    try:
        from partner.agents.openclaw_adapter import OpenClawAdapter

        out["openclaw"] = OpenClawAdapter
    except ImportError:
        pass
    try:
        from partner.other_adapters import (
            AutoGPTAdapter,
            CrewAIAdapter,
            GptmeAdapter,
            OpenHandsAdapter,
        )

        out.update({"autogpt": AutoGPTAdapter, "openhands": OpenHandsAdapter,
                    "crewai": CrewAIAdapter, "gptme": GptmeAdapter})
    except ImportError:
        pass
    return out


def _benchmark_acceptance(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper: benchmark is a legacy capability, import it on call only."""
    from partner.benchmark.run_acceptance import evaluate_run

    return evaluate_run(*args, **kwargs)


def _run_eval_task(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper: eval is a product capability, import it on call only."""

    from partner.eval.task import run_eval_task

    return run_eval_task(*args, **kwargs)


def _run_node_step(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper: orchestration capability behind the kernel port (P2b)."""

    from partner.orchestration.workflow import run_scheduled_step

    return run_scheduled_step(*args, **kwargs)


def _record_graph_run(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper: scheduler-dispatched workflow run recorder (P3b)."""

    from partner.orchestration.workflow import record_scheduled_run

    return record_scheduled_run(*args, **kwargs)


def _run_workflow_document(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper: run one workflow document mapping (model-facing tool port)."""

    from partner.orchestration.workflow import run_workflow_document

    return run_workflow_document(*args, **kwargs)


def _build_task_scheduler(
    workspace: Any, *, worker_id: str = "", lease_seconds: float = 120.0
) -> Any:
    """Compose the task-graph scheduler provider (task graph step 8)."""

    from partner.orchestration.scheduler import TaskScheduler
    from partner.orchestration.task_store import JsonTaskStore

    return TaskScheduler(
        JsonTaskStore(workspace),
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def _providers() -> "dict[str, Any]":
    from partner.adapters import direct_api
    from partner.events import _llm as _events_llm_utils
    from partner.events import interaction as _events_interaction
    from partner.adapters.adapter import DirectAdapter, create_adapter
    from partner.application.service import PartnerApplicationService
    from partner.application.submit_client import SubmitPayload, submit
    from partner.event_flows.registry import build_flow_registry
    from partner.events import builtin_definitions
    from partner.events._llm import call_model
    from partner.events.cycle import enrich as cycle_enrich
    from partner.events.orchestration import orchestration_assess
    from partner.events.project import action_execute_inline
    from partner.events.research.supervision import monitor_compose, monitor_judge
    from partner.evolution.code_invention_lab import (
        _apply_exact_unified_diff,
        _patch_paths,
    )
    from partner.evolution.single_step_foresight import resolve_foresight
    from partner.governance.candidate_skills import load_candidate_skills
    from partner.governance.evolution_events import append_evolution_event
    from partner.governance.maturity_gates import assess_sprint24
    from partner.governance.models import IterationReceipt, NextAction, now_iso
    from partner.governance.storage import atomic_json, workspace_root
    from partner.learn.bdk_ocamms_promotion_guard import (
        _load_candidate,
        bdk_ocamms_promotion_guard,
    )
    from partner.mind.decision_handoff import (
        dispatch_to_decision_loop,
        signals_count,
    )
    from partner.runtime.event_run_log import EventRunLog
    from partner.governance.scheduler import effective_max_active
    from partner.index import kernel_bridge
    from partner.memory.event_memory import MemoryProjector
    from partner.messaging.control import active_controls
    from partner.messaging.publish_gate import last_push_ts, publish_gate
    from partner.projects.dynamic_project_registry import DynamicProjectRegistry
    from partner.projects.project_state import get_project_dir
    from partner.projects.session_context import SessionContext
    from partner.orchestration.job_bridge import JobTaskBridge

    return {
        "adapters": {
            "create_adapter": create_adapter,
            "DirectAdapter": DirectAdapter,
            "direct_api": direct_api,
        },
        "messaging": {
            "publish_gate": publish_gate,
            "last_push_ts": last_push_ts,
            "active_controls": active_controls,
        },
        "projects": {
            "registry_cls": DynamicProjectRegistry,
            "session_context_cls": SessionContext,
            "project_dir": get_project_dir,
        },
        "governance": {
            "IterationReceipt": IterationReceipt,
            "NextAction": NextAction,
            "effective_max_active": effective_max_active,
            "load_candidate_skills": load_candidate_skills,
        },
        "application": {"SubmitPayload": SubmitPayload, "submit": submit},
        "app_service": {"service_cls": PartnerApplicationService},
        "memory": {"MemoryProjector": MemoryProjector},
        "job_task_bridge": {"factory": JobTaskBridge},
        "task_scheduler": {"factory": _build_task_scheduler},
        "flows": {"build_flow_registry": build_flow_registry},
        "event_llm": {"call_model": call_model},
        "events_definitions": {
            "builtin_definitions": builtin_definitions,
            "orchestration_assess": orchestration_assess,
        },
        "runtime_events": {
            "action_execute_inline": action_execute_inline,
            "cycle_enrich": cycle_enrich,
            "monitor_judge": monitor_judge,
            "monitor_compose": monitor_compose,
        },
        "evolution_runtime": {
            "resolve_foresight": resolve_foresight,
            "code_patch_helpers": (_apply_exact_unified_diff, _patch_paths),
        },
        "events_interaction": {"module": _events_interaction},
        "events_llm_utils": {"module": _events_llm_utils},
        "run_log": {"cls": EventRunLog},
        "governance_tools": {
            "assess_sprint24": assess_sprint24,
            "now_iso": now_iso,
            "atomic_json": atomic_json,
            "workspace_root": workspace_root,
            "append_evolution_event": append_evolution_event,
        },
        "decision_handoff": {
            "dispatch_to_decision_loop": dispatch_to_decision_loop,
            "signals_count": signals_count,
        },
        "bdk_promotion_guard": {
            "bdk_ocamms_promotion_guard": bdk_ocamms_promotion_guard,
            "_load_candidate": _load_candidate,
        },
        "api_config": {"resolve": direct_api._resolve_api_json},  # type: ignore[attr-defined]
        "optional_adapters": _optional_adapters(),
        "benchmark": {"evaluate_run": _benchmark_acceptance},
        "eval_task": {"run": _run_eval_task},
        "node_step_executor": {"run": _run_node_step},
        "graph_run_recorder": {"record": _record_graph_run},
        "workflow_runner": {"run_document": _run_workflow_document},
        "_storage": dict(kernel_bridge.PROVIDERS),
    }


def install(force: bool = False) -> None:
    """Bind every kernel port to its real implementation (idempotent)."""
    global _INSTALLED
    if _INSTALLED and not force:
        return
    providers = _providers()
    storage.bind_defaults(providers.pop("_storage"))
    for name, value in providers.items():
        ports.bind(name, value)
    _INSTALLED = True


def ensure_installed() -> None:
    if not _INSTALLED:
        install()


def installed() -> bool:
    return _INSTALLED


def storage_providers() -> "dict[str, Any]":
    """Return the index-backed storage provider bundle (used by kernel.storage)."""
    from partner.index import kernel_bridge

    return dict(kernel_bridge.PROVIDERS)
