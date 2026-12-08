"""Kernel ports: named providers the kernel must not import itself.

The kernel layer (``runtime``, ``event_fabric``, ``agent`` ...) needs model
adapters, messaging gates, project registries and a few product records, but it
must not import those higher layers.  This module is the kernel-side interface:
every dependency is a named port resolved through :func:`bind` at boot.

* Production: :mod:`partner.boot.composer` binds every port (it is the
  composition root; the only upward import the kernel has, deferred).
* Tests / alternative deployments: replace any port with :func:`bind`.
* Missing wiring fails loudly with :class:`PortUnavailable` instead of an
  ImportError deep inside a worker.

Keep this module import-time dependency-free: the only partner import is the
deferred composition-root call inside :func:`_ensure_defaults`.
"""

from __future__ import annotations

from typing import Any

BINDINGS: "dict[str, Any]" = {}


class PortUnavailable(RuntimeError):
    """A kernel port was requested before the composition root bound it."""


def bind(name: str, value: Any) -> None:
    BINDINGS[str(name)] = value


def unbind(name: "str | None" = None) -> None:
    if name is None:
        BINDINGS.clear()
    else:
        BINDINGS.pop(str(name), None)


def _ensure_defaults() -> None:
    # The kernel's single documented upward edge: ask the composition root to
    # install the real providers on first use.
    from partner.boot.composer import ensure_installed

    ensure_installed()


def provider(name: str) -> Any:
    if name in BINDINGS:
        return BINDINGS[name]
    _ensure_defaults()
    if name in BINDINGS:
        return BINDINGS[name]
    raise PortUnavailable(
        f"kernel port {name!r} is not bound; call partner.boot.composer.install() "
        f"or bind it explicitly for this deployment"
    )


# --------------------------------------------------------------------------
# Semantic helpers (the API kernel modules call).
# --------------------------------------------------------------------------

def _port(name: str) -> Any:
    return provider(name)


def create_adapter(backend: str, workspace_path: str, model: Any = None, provider: Any = None) -> Any:
    return _port("adapters")["create_adapter"](
        backend, workspace_path, model=model, provider=provider
    )


def direct_adapter_class() -> Any:
    return _port("adapters")["DirectAdapter"]


def direct_api() -> Any:
    return _port("adapters")["direct_api"]


def publish_gate(**kwargs: Any) -> dict:
    return _port("messaging")["publish_gate"](**kwargs)


def last_push_ts(workspace: Any) -> float:
    return _port("messaging")["last_push_ts"](workspace)


def active_controls(root: Any, *, persona_hint: str = "") -> list:
    return _port("messaging")["active_controls"](root, persona_hint=persona_hint)


def project_registry(workspace_root: Any) -> Any:
    return _port("projects")["registry_cls"](workspace_root=workspace_root)


def session_context(workspace_root: Any) -> Any:
    return _port("projects")["session_context_cls"](workspace_root=workspace_root)


def effective_max_active(root: Any) -> int:
    return _port("governance")["effective_max_active"](root)


def iteration_receipt_models() -> tuple:
    governance = _port("governance")
    return governance["IterationReceipt"], governance["NextAction"]


def load_candidate_skills(root: Any) -> list:
    return _port("governance")["load_candidate_skills"](root)


def submit_client() -> tuple:
    application = _port("application")
    return application["SubmitPayload"], application["submit"]


def memory_projector(workspace: Any) -> Any:
    return _port("memory")["MemoryProjector"](workspace)


__all__ = [
    "BINDINGS",
    "PortUnavailable",
    "bind",
    "unbind",
    "provider",
    "create_adapter",
    "direct_adapter_class",
    "direct_api",
    "publish_gate",
    "last_push_ts",
    "active_controls",
    "project_registry",
    "session_context",
    "effective_max_active",
    "iteration_receipt_models",
    "load_candidate_skills",
    "submit_client",
    "memory_projector",
]
