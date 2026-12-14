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

import importlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from partner.kernel import ports, storage

logger = logging.getLogger("partner.boot.composer")

_INSTALLED = False
#: Declarative composition runtime when config/composition.json exists.
_COMPOSITION: Any = None
#: Environment override for the declarative provider-patch file.
OVERRIDES_ENV = "PARTNER_COMPOSER_OVERRIDES"
#: Optional repo-level patch layer (declarative composition).
DEFAULT_OVERRIDES = Path(__file__).resolve().parents[2] / "config" / "composer_overrides.json"
_OVERRIDE_REPORT: dict[str, Any] = {"path": "", "applied": [], "skipped": [], "error": ""}


def _resolve_symbol(spec: Any) -> Any:
    """Resolve ``"package.module:function"`` into the callable/object."""

    text = str(spec or "").strip()
    if ":" not in text:
        raise ValueError(f"override spec must look like 'module:attr', got {text!r}")
    module_name, _, attr = text.partition(":")
    module = importlib.import_module(module_name.strip())
    return getattr(module, attr.strip())


def _apply_declarative_overrides(providers: dict[str, Any]) -> dict[str, Any]:
    """Apply a declarative provider patch layer over the composed providers.

    The composition root stays the place that knows both layers; a JSON patch can
    re-bind one provider entry to another implementation without editing Python:

        {"bind": {"eval_task": {"run": "my_module:my_run"},
                  "task_scheduler": {"factory": "my_module:my_factory"}}}
    """

    global _OVERRIDE_REPORT
    report: dict[str, Any] = {"path": "", "applied": [], "skipped": [], "error": ""}
    raw_path = str(os.environ.get(OVERRIDES_ENV) or "").strip()
    path = Path(raw_path).expanduser() if raw_path else DEFAULT_OVERRIDES
    report["path"] = str(path)
    if not path.is_file():
        _OVERRIDE_REPORT = report
        return report
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.warning("composer override file unreadable: %s", report["error"])
        _OVERRIDE_REPORT = report
        return report
    bindings = data.get("bind") if isinstance(data, dict) else None
    if not isinstance(bindings, dict):
        report["error"] = "override file requires an object field 'bind'"
        _OVERRIDE_REPORT = report
        return report
    for port_name, entries in bindings.items():
        port_name = str(port_name)
        if port_name not in providers:
            report["skipped"].append(f"{port_name}: unknown port")
            continue
        if not isinstance(entries, dict):
            report["skipped"].append(f"{port_name}: entries must be an object")
            continue
        base = providers[port_name]
        provider = dict(base) if isinstance(base, dict) else {"run": base}
        changed = False
        for key, spec in entries.items():
            key = str(key)
            try:
                provider[key] = _resolve_symbol(spec)
                report["applied"].append(f"{port_name}.{key}")
                changed = True
            except Exception as exc:  # noqa: BLE001 - keep the default binding
                report["skipped"].append(f"{port_name}.{key}: {type(exc).__name__}: {exc}")
        if changed:
            providers[port_name] = provider
    if report["applied"] or report["skipped"]:
        logger.info("composer overrides %s: applied=%s skipped=%s",
                    report["path"], report["applied"], report["skipped"])
    _OVERRIDE_REPORT = report
    return report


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


def _submit_self_improvement(*args: Any, **kwargs: Any) -> Any:
    from partner.application.orchestrator import orchestrate_submit

    return orchestrate_submit(*args, **kwargs)


def _resource_catalog_cls() -> Any:
    from partner.index.resource_catalog import ResourceCatalog

    return ResourceCatalog


def _evidence_gate_adapter_factory() -> Any:
    """Lazy factory for the independent evidence gate adapter (bound at boot)."""

    from partner.events.evidence_gate import build_adapter

    return build_adapter


def _maybe_trigger_runtime_auto_lab(*args: Any, **kwargs: Any) -> Any:
    from partner.evolution.auto_lab import maybe_trigger_runtime_auto_lab

    return maybe_trigger_runtime_auto_lab(*args, **kwargs)


def _providers() -> "dict[str, Any]":
    from partner.adapters import direct_api
    from partner.events import _llm as _events_llm_utils
    from partner.events import interaction as _events_interaction
    from partner.adapters.adapter import DirectAdapter, create_adapter
    from partner.application.service import PartnerApplicationService
    from partner.application.submit_client import SubmitPayload, submit
    from partner.event_flows.governed import (flow_candidate_files as _flow_candidate_files,
                                              stage_flow_candidate as _stage_flow_candidate,
                                              validate_flow_candidate as _validate_flow_candidate)
    from partner.event_flows.loader import load_flow_definitions as _load_flow_definitions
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
        "flow_candidates": {
            "validate": _validate_flow_candidate,
            "stage": _stage_flow_candidate,
            "files": _flow_candidate_files,
        },
        "flow_catalog": {"definitions": _load_flow_definitions},
        "auto_lab": {"maybe_trigger_runtime_auto_lab": _maybe_trigger_runtime_auto_lab},
        # Evidence gate: component is host-independent; only this adapter is
        # bound here.  Subscription is env-gated (see install()).
        "evidence_gate": {"adapter_factory": _evidence_gate_adapter_factory},
        "resource_catalog": {"ResourceCatalog": _resource_catalog_cls},
        "self_improvement_submit": {"submit": _submit_self_improvement},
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
    _apply_declarative_overrides(providers)
    storage.bind_defaults(providers.pop("_storage"))
    _apply_composition(providers)
    for name, value in providers.items():
        ports.bind(name, value)
    # Optional startup subscription for real events/replays; default off so
    # boot remains side-effect free unless explicitly configured.
    try:
        from partner.events.evidence_gate import maybe_start_from_env
        maybe_start_from_env()
    except Exception:  # noqa: BLE001 - optional adapter must not break boot
        logger.warning("evidence gate subscription skipped", exc_info=True)
    _INSTALLED = True


def _apply_composition(providers: dict[str, Any]) -> None:
    """Start the optional declarative composition and merge its provides."""

    global _COMPOSITION
    try:
        from partner.boot.composition import Composition

        composition = Composition.default()
        if composition is None:
            return
        composition.start()
        bound = composition.bind_into(providers)
        _COMPOSITION = composition
        logger.info("declarative composition started: rows=%s bound=%s",
                    len(composition.rows), bound)
    except Exception:  # noqa: BLE001 - declarative layer must not break boot
        logger.warning("declarative composition skipped", exc_info=True)


def composition_runtime() -> Any:
    """Return the started Composition, if a profile was configured."""

    return _COMPOSITION


def overrides_report() -> dict[str, Any]:
    """Last declarative patch-layer report (path, applied, skipped, error)."""

    return dict(_OVERRIDE_REPORT)


def ensure_installed() -> None:
    if not _INSTALLED:
        install()


def installed() -> bool:
    return _INSTALLED


def storage_providers() -> "dict[str, Any]":
    """Return the index-backed storage provider bundle (used by kernel.storage)."""
    from partner.index import kernel_bridge

    return dict(kernel_bridge.PROVIDERS)
