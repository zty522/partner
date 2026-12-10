"""Marker plugins used by profile bundles (side-effect-free by design).

Bundles need real, startable rows so ``--dump-config``, profile switching,
isolate and lifecycle tests exercise the same runtime as future desktop/remote
plugs.  Markers only expose identity + lifecycle; they never touch I/O.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


class Marker:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = dict(config or {})
        self.name = str(self.config.get("name") or "marker")
        self.started = False

    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"started": self.name}

    def stop(self) -> None:
        self.started = False

    def health(self) -> Dict[str, Any]:
        return {"status": "ok" if self.started else "stopped", "name": self.name}

    def describe(self) -> Dict[str, Any]:
        return {"name": self.name, "kind": "marker", "started": self.started,
                "config": dict(self.config)}


def build(config: Optional[Dict[str, Any]] = None) -> Marker:
    return Marker(config)


def build_fail(config: Optional[Dict[str, Any]] = None) -> Marker:
    raise RuntimeError("marker failure (isolate test)")


__all__ = ["Marker", "build", "build_fail"]
