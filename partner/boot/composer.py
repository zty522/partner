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


def _providers() -> "dict[str, Any]":
    from partner.adapters import direct_api
    from partner.adapters.adapter import DirectAdapter, create_adapter
    from partner.application.service import PartnerApplicationService
    from partner.application.submit_client import SubmitPayload, submit
    from partner.event_flows.registry import build_flow_registry
    from partner.events import builtin_definitions
    from partner.events._llm import call_model
    from partner.events.cycle import enrich as cycle_enrich
    from partner.events.orchestration import orchestration_assess
    from partner.events.project import action_execute_inline
    from partner.events.supervision import monitor_compose, monitor_judge
    from partner.evolution.code_invention_lab import (
        _apply_exact_unified_diff,
        _patch_paths,
    )
    from partner.evolution.single_step_foresight import resolve_foresight
    from partner.governance.candidate_skills import load_candidate_skills
    from partner.governance.models import IterationReceipt, NextAction
    from partner.governance.scheduler import effective_max_active
    from partner.index import kernel_bridge
    from partner.memory.event_memory import MemoryProjector
    from partner.messaging.control import active_controls
    from partner.messaging.publish_gate import last_push_ts, publish_gate
    from partner.projects.dynamic_project_registry import DynamicProjectRegistry
    from partner.projects.project_state import get_project_dir
    from partner.projects.session_context import SessionContext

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
