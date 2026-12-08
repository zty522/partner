"""Component protocol v1 error codes and the typed error object.

Every hard constraint of the component registry raises :class:`ComponentError`
with one of the stable ``ERR_COMPONENT_*`` codes below.  The object is small,
JSON-serializable and carries the offending *field path* so the failure can be
shown as ``name: pattern`` (see ``docs/spec/component_protocol.md`` §9).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

# ── error codes (stable, part of the protocol contract) ──────────────────────
ERR_COMPONENT_MANIFEST = "ERR_COMPONENT_MANIFEST"
"""manifest is missing fields / fails the JSON Schema."""

ERR_COMPONENT_API_VERSION = "ERR_COMPONENT_API_VERSION"
"""manifest.api_version is not supported (currently only ``1``)."""

ERR_COMPONENT_DUPLICATE = "ERR_COMPONENT_DUPLICATE"
"""component name is registered twice (or collides with a built-in)."""

ERR_COMPONENT_DEPENDENCY = "ERR_COMPONENT_DEPENDENCY"
"""a ``requires`` entry cannot be satisfied."""

ERR_COMPONENT_ENTRYPOINT = "ERR_COMPONENT_ENTRYPOINT"
"""entrypoint file/function is missing, invalid or not importable."""

ERR_COMPONENT_START = "ERR_COMPONENT_START"
"""build()/start()/stop() raised, or the built object is not a component."""

ERROR_CODES = frozenset(
    {
        ERR_COMPONENT_MANIFEST,
        ERR_COMPONENT_API_VERSION,
        ERR_COMPONENT_DUPLICATE,
        ERR_COMPONENT_DEPENDENCY,
        ERR_COMPONENT_ENTRYPOINT,
        ERR_COMPONENT_START,
    }
)


class ComponentError(Exception):
    """Structured component-protocol failure.

    Attributes
    ----------
    code:
        One of :data:`ERROR_CODES`.
    message:
        Short machine-readable keyword (``"pattern"``, ``"required"``,
        ``"file not found: component.py"`` …).
    field:
        Instance/manifest path where the problem was found
        (``"name"``, ``"requires.llm"``, ``"entrypoint"``).
    details:
        Optional extra JSON-serializable payload (e.g. the full schema
        ``errors`` list).
    """

    def __init__(
        self,
        code: str,
        message: str = "",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.code = code
        self.message = message or code
        self.field = field
        self.details = dict(details or {})
        super().__init__(self.__str__())

    def __str__(self) -> str:
        if self.field:
            return f"{self.code} {self.field}: {self.message}"
        return f"{self.code} {self.message}"

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable representation (no exception objects)."""
        return {
            "code": self.code,
            "field": self.field,
            "message": self.message,
            "details": self.details,
        }
