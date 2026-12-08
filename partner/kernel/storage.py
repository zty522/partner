"""Kernel-facing storage façade.

The kernel layer (``runtime``, ``event_fabric``) needs job/index reads to run
Jobs, but it must not import the storage implementation (``partner.index``),
which is a capability provider one layer up.  This module is the hinge:

* the public helpers below are the *interface* the kernel is allowed to use;
* the concrete providers are resolved lazily from ``partner.index`` and cached
  the first time they are needed (production behaviour unchanged);
* any provider can be replaced with :func:`bind` — tests and alternative
  storage backends inject their own implementation without touching kernel
  code.  ``partner/web/app.py`` and the runtime entry points bind eagerly when
  they want to guarantee the backend is installed at boot.

Keep this module import-time dependency-free: the only partner imports are
inside :func:`_defaults`.
"""

from __future__ import annotations

from typing import Any

BINDINGS: "dict[str, Any]" = {}
_DEFAULTS: "dict[str, Any] | None" = None


def bind(name: str, provider: Any) -> None:
    """Override a storage provider (job_repository_init, related_jobs, ...)."""
    BINDINGS[str(name)] = provider


def unbind(name: "str | None" = None) -> None:
    if name is None:
        BINDINGS.clear()
    else:
        BINDINGS.pop(str(name), None)


def bind_defaults(providers: "dict[str, Any]") -> None:
    """Install the default provider bundle (the composition root calls this)."""
    global _DEFAULTS
    _DEFAULTS = dict(providers)


def _defaults() -> "dict[str, Any]":
    """Lazily ask the composition root for the storage provider bundle."""
    global _DEFAULTS
    if _DEFAULTS is not None:
        return _DEFAULTS
    # The composition root is the kernel's only documented upward edge.
    from partner.boot.composer import storage_providers

    _DEFAULTS = dict(storage_providers())
    return _DEFAULTS


def _provider(name: str) -> Any:
    if name in BINDINGS:
        return BINDINGS[name]
    return _defaults()[name]


# --------------------------------------------------------------------------
# Public kernel API (single import site for the runtime/event_fabric layers).
# --------------------------------------------------------------------------

def job_repository(workspace: Any) -> Any:
    """Open (and initialise once) the authoritative Job repository."""
    return _provider("job_repository_init")(workspace)


def connect_existing_jobs(workspace: Any) -> Any:
    """Connect to an already-built Job database (no schema bootstrap)."""
    return _provider("connect_existing")(workspace)


def job_records(workspace: Any, **kwargs: Any) -> Any:
    return _provider("job_records")(workspace, **kwargs)


def related_jobs(workspace: Any, root_event_id: str, **kwargs: Any) -> Any:
    return _provider("related_jobs")(workspace, root_event_id, **kwargs)


def resource_catalog(workspace: Any) -> Any:
    return _provider("ResourceCatalog")(workspace)


def register_runtime(path: Any, value: dict) -> Any:
    return _provider("register_runtime")(path, value)


def build_jobrecord(record: dict) -> Any:
    return _provider("build_jobrecord")(record)


def stream_projection(workspace: Any) -> Any:
    """Incremental projection over the append-only event/summary streams."""
    return _provider("StreamProjection")(workspace)


def sqlite_connection(db: Any) -> Any:
    """Open the sqlite connection backing a stream projection."""
    return _provider("get_connection")(db)


def artifact_repository(workspace: Any) -> Any:
    """Open the artifact index (registration and lookup)."""
    return _provider("artifact_repository_init")(workspace)


def install_worker_patches() -> None:
    """Install the index fast-path patches on the shared Event worker."""
    _provider("install_ledger_patch")()
    _provider("install_worker_patch")()


__all__ = [
    "BINDINGS",
    "bind",
    "unbind",
    "bind_defaults",
    "job_repository",
    "connect_existing_jobs",
    "job_records",
    "related_jobs",
    "resource_catalog",
    "register_runtime",
    "build_jobrecord",
    "stream_projection",
    "sqlite_connection",
    "artifact_repository",
    "install_worker_patches",
]
