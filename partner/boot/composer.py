"""Composition root: bind real providers into the kernel ports.

The kernel may not import capability/product layers.  This module is the only
place that knows both sides: it imports the implementations and binds them into
``partner.kernel.ports`` (and the storage providers into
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
    from partner.application.submit_client import SubmitPayload, submit
    from partner.governance.candidate_skills import load_candidate_skills
    from partner.governance.models import IterationReceipt, NextAction
    from partner.governance.scheduler import effective_max_active
    from partner.index import kernel_bridge
    from partner.memory.event_memory import MemoryProjector
    from partner.messaging.control import active_controls
    from partner.messaging.publish_gate import last_push_ts, publish_gate
    from partner.projects.dynamic_project_registry import DynamicProjectRegistry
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
        },
        "governance": {
            "IterationReceipt": IterationReceipt,
            "NextAction": NextAction,
            "effective_max_active": effective_max_active,
            "load_candidate_skills": load_candidate_skills,
        },
        "application": {"SubmitPayload": SubmitPayload, "submit": submit},
        "memory": {"MemoryProjector": MemoryProjector},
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
