"""Machine-readable spec contracts for Partner.

``partner/spec/schemas/*.schema.json`` are the canonical JSON Schema files;
:mod:`partner.spec.loader` loads them and provides embedded fallbacks.
"""

from __future__ import annotations

from .loader import (
    list_schemas,
    load_component_schema,
    load_schema,
    schema_dir,
)

__all__ = [
    "list_schemas",
    "load_component_schema",
    "load_schema",
    "schema_dir",
]
