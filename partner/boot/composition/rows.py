"""Plugin rows of the declarative composition (profile layer).

A row is the unit the composition root can enable/disable/inject/isolate.  It is
data only: parsing and validation live here, lifecycle lives in ``runtime``.

Row fields follow a Cordis-style shape:

* ``id``       unique row key used by patch layers and ``inject``;
* ``name``     human label;
* ``module``   Python module implementing lifecycle hooks (start/stop/health/describe);
* ``factory``  optional attribute on the module returning the plugin object;
* ``provides`` declared capabilities, ``{port: {key: "module:symbol"}}``;
* ``inject``   ids this row depends on (started earlier, can read their provides);
* ``isolate``  a failing row must not break the rest of the composition;
* ``disabled`` row is loaded but not started;
* ``config``   arbitrary JSON passed to the factory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

ROW_FIELDS = ("id", "name", "module", "factory", "provides", "inject", "isolate",
              "disabled", "config")


class CompositionError(ValueError):
    """A profile, layer or row is malformed."""


def _require_str(value: Any, field_name: str, row_id: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise CompositionError(f"row {row_id!r}: {field_name} must be a non-empty string")
    return text


@dataclass
class PluginRow:
    id: str
    name: str = ""
    module: str = ""
    factory: str = ""
    provides: Dict[str, Dict[str, str]] = field(default_factory=dict)
    inject: List[str] = field(default_factory=list)
    isolate: bool = False
    disabled: bool = False
    config: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.id = _require_str(self.id, "id", str(self.id))
        self.name = str(self.name or self.id)
        self.inject = [str(item) for item in (self.inject or []) if str(item).strip()]
        provided: Dict[str, Dict[str, str]] = {}
        raw = self.provides or {}
        if not isinstance(raw, dict):
            raise CompositionError(f"row {self.id!r}: provides must be an object")
        for port, entries in raw.items():
            if not isinstance(entries, dict):
                raise CompositionError(f"row {self.id!r}: provides[{port}] must be an object")
            provided[str(port)] = {str(key): str(value) for key, value in entries.items()}
        self.provides = provided
        if not isinstance(self.config, dict):
            raise CompositionError(f"row {self.id!r}: config must be an object")

    @classmethod
    def from_dict(cls, payload: Any, *, fallback_id: str = "") -> "PluginRow":
        if not isinstance(payload, dict):
            raise CompositionError("plugin row must be an object")
        unknown = set(payload) - set(ROW_FIELDS)
        if unknown:
            raise CompositionError(f"row {payload.get('id') or fallback_id!r}: unknown fields {sorted(unknown)}")
        return cls(
            id=str(payload.get("id") or fallback_id),
            name=str(payload.get("name") or ""),
            module=str(payload.get("module") or ""),
            factory=str(payload.get("factory") or ""),
            provides=dict(payload.get("provides") or {}),
            inject=list(payload.get("inject") or []),
            isolate=bool(payload.get("isolate", False)),
            disabled=bool(payload.get("disabled", False)),
            config=dict(payload.get("config") or {}),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "module": self.module,
            "factory": self.factory, "provides": self.provides,
            "inject": list(self.inject), "isolate": self.isolate,
            "disabled": self.disabled, "config": dict(self.config),
        }
