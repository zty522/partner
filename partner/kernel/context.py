# -*- coding: utf-8 -*-
"""KernelContext: the dependency-injection container that keeps the kernel
layer free of concrete capability imports.

Both directions are explicit:

* a capability/product component registers itself (or is registered by the
  app bootstrap) under a stable name;
* kernel code (agent loop, runtime worker, event fabric) asks the context for
  a *protocol* implementation by name.

The container is intentionally tiny: an in-process registry with versions and
a machine-readable ``describe()`` (used by the component registry and by
self-evolution to discover what exists).
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from .errors import DuplicateServiceError, MissingServiceError


class KernelContext:
    """Thread-safe service registry shared by the kernel and components."""

    def __init__(self, *, settings: Optional[Dict[str, Any]] = None) -> None:
        self._lock = threading.RLock()
        self._services: Dict[str, Dict[str, Any]] = {}
        self.settings: Dict[str, Any] = dict(settings or {})

    # -- mutation -----------------------------------------------------------
    def register(self, name: str, service: Any, *, version: str = "1", replace: bool = False) -> Any:
        """Register ``service`` under ``name``; returns the service."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("service name must be a non-empty string")
        with self._lock:
            if name in self._services and not replace:
                raise DuplicateServiceError(f"service already registered: {name}")
            self._services[name] = {"name": name, "service": service, "version": str(version)}
        return service

    def unregister(self, name: str) -> bool:
        with self._lock:
            return self._services.pop(name, None) is not None

    # -- lookup -------------------------------------------------------------
    def get(self, name: str, default: Any = None) -> Any:
        with self._lock:
            entry = self._services.get(name)
        return default if entry is None else entry["service"]

    def require(self, name: str) -> Any:
        with self._lock:
            entry = self._services.get(name)
        if entry is None:
            raise MissingServiceError(f"required service not registered: {name}")
        return entry["service"]

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._services

    # -- introspection ------------------------------------------------------
    def describe(self) -> List[Dict[str, Any]]:
        """Machine-readable list of registered services (for self-evolution)."""
        with self._lock:
            entries = list(self._services.values())
        return [
            {
                "name": entry["name"],
                "version": entry["version"],
                "impl": f"{type(entry['service']).__module__}.{type(entry['service']).__name__}",
            }
            for entry in sorted(entries, key=lambda item: item["name"])
        ]

    def snapshot(self) -> Dict[str, Any]:
        """Small JSON-safe view (no service objects)."""
        return {"services": self.describe(), "settings": dict(self.settings)}
