"""Component protocol v1: manifest, lifecycle protocol, context, entrypoint.

A component is one directory::

    partner/components/<name>/
    ├── manifest.json   # validated against partner/spec/schemas/component.schema.json
    ├── component.py    # def build(ctx) -> component object
    └── README.md       # human/evolution readable docs

Lifecycle: ``load_manifest → validate → resolve_entrypoint → build(ctx) → start()``.
Both sync and async component methods are supported; the registry drives them
through :func:`_maybe_await`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from ..spec.loader import load_schema
from .errors import (
    ERR_COMPONENT_API_VERSION,
    ERR_COMPONENT_DEPENDENCY,
    ERR_COMPONENT_ENTRYPOINT,
    ERR_COMPONENT_MANIFEST,
    ComponentError,
)

SUPPORTED_API_VERSIONS = frozenset({1})
"""Component protocol versions accepted by this implementation."""

COMPONENT_KINDS = (
    "tool",
    "llm",
    "flow",
    "projection",
    "capability",
    "policy",
    "storage",
)
"""The seven component kinds defined by the protocol."""


# ── manifest ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ComponentManifest:
    """Validated ``manifest.json`` of one component.

    Field names and semantics mirror
    ``partner/spec/schemas/component.schema.json`` exactly.
    """

    name: str
    version: str
    kind: str
    summary: str
    api_version: int
    entrypoint: str
    docs: str
    provides: Dict[str, str] = field(default_factory=dict)
    requires: Dict[str, str] = field(default_factory=dict)
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Dict[str, Any] = field(default_factory=dict)
    emits: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    owner: Optional[str] = None
    enabled: bool = True

    # ── serialization ───────────────────────────────────────────────────
    def to_dict(self) -> Dict[str, Any]:
        """Return the manifest as a JSON-serializable dict (schema order)."""

        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": self.summary,
            "api_version": self.api_version,
            "entrypoint": self.entrypoint,
            "docs": self.docs,
            "provides": dict(self.provides),
            "requires": dict(self.requires),
            "inputs": dict(self.inputs),
            "outputs": dict(self.outputs),
            "emits": list(self.emits),
            "tags": list(self.tags),
            "owner": self.owner,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ComponentManifest":
        """Build a manifest from an already-validated manifest dict."""

        return cls(
            name=data["name"],
            version=data["version"],
            kind=data["kind"],
            summary=data["summary"],
            api_version=data["api_version"],
            entrypoint=data["entrypoint"],
            docs=data["docs"],
            provides=dict(data.get("provides") or {}),
            requires=dict(data.get("requires") or {}),
            inputs=dict(data.get("inputs") or {}),
            outputs=dict(data.get("outputs") or {}),
            emits=list(data.get("emits") or []),
            tags=list(data.get("tags") or []),
            owner=data.get("owner"),
            enabled=bool(data.get("enabled", True)),
        )


def load_manifest(path: Path) -> ComponentManifest:
    """Read and validate a component ``manifest.json``.

    ``path`` may point at the manifest file or at the component directory.

    Raises
    ------
    ComponentError
        ``ERR_COMPONENT_MANIFEST`` when the file cannot be read/parsed or does
        not satisfy the schema (``field`` holds the first bad instance path),
        ``ERR_COMPONENT_API_VERSION`` when ``api_version`` is not supported.
    """

    manifest_path = Path(path)
    if manifest_path.is_dir():
        manifest_path = manifest_path / "manifest.json"

    try:
        text = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ComponentError(
            ERR_COMPONENT_MANIFEST,
            message=f"cannot read manifest: {exc}",
            field="manifest.json",
        ) from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ComponentError(
            ERR_COMPONENT_MANIFEST,
            message=f"invalid json: {exc.msg}",
            field=f"manifest.json:{exc.lineno}",
        ) from exc

    if not isinstance(data, dict):
        raise ComponentError(
            ERR_COMPONENT_MANIFEST,
            message="manifest must be a JSON object",
            field="manifest.json",
        )

    # api_version is checked before generic schema validation so callers get
    # the specific protocol error even when the manifest is otherwise valid.
    if "api_version" in data and data["api_version"] not in SUPPORTED_API_VERSIONS:
        raise ComponentError(
            ERR_COMPONENT_API_VERSION,
            message=(
                f"unsupported api_version {data['api_version']!r}; "
                f"supported: {sorted(SUPPORTED_API_VERSIONS)}"
            ),
            field="api_version",
        )

    schema_errors = _validate_manifest_dict(data)
    if schema_errors:
        first = schema_errors[0]
        raise ComponentError(
            ERR_COMPONENT_MANIFEST,
            message=str(first.get("message") or "invalid"),
            field=str(first.get("path") or "manifest"),
            details={"errors": schema_errors},
        )

    return ComponentManifest.from_dict(data)


def _validate_manifest_dict(data: Dict[str, Any]) -> List[Dict[str, str]]:
    """Validate a manifest dict against the canonical component schema."""

    from .spec_validate import validate  # local import keeps import graph light

    schema = load_schema("component")
    return validate(data, schema)


# ── lifecycle protocol ───────────────────────────────────────────────────────
@runtime_checkable
class ComponentProtocol(Protocol):
    """Structural protocol every component object satisfies.

    ``start`` / ``stop`` / ``health`` / ``describe`` may be sync **or** async
    functions; the registry wraps calls with :func:`_maybe_await`.  The
    registry also attaches the owning :class:`ComponentManifest` to the
    instance as ``component.manifest`` before calling ``start()``.
    """

    manifest: ComponentManifest

    def start(self) -> Any: ...

    def stop(self) -> Any: ...

    def health(self) -> Any: ...

    def describe(self) -> Any: ...


async def _maybe_await(value: Any) -> Any:
    """Return ``value``, awaiting it first when it is awaitable."""

    if inspect.isawaitable(value):
        return await value
    return value


# ── component context ────────────────────────────────────────────────────────
def _noop_emit(event_type: str, payload: Any = None) -> None:
    """Default ``ctx.emit`` that discards events (used in bare tests)."""

    return None


def _noop_log() -> Any:
    return logging.getLogger("partner.components")


@dataclass
class ComponentContext:
    """The only surface through which a component touches the outside world.

    Components must not import each other's implementation modules or read
    secrets from the environment; everything goes through ``ctx``.
    """

    workspace: Path
    settings: Dict[str, Any] = field(default_factory=dict)
    log: Any = None
    emit: Callable[..., Any] = _noop_emit
    services: Dict[str, Any] = field(default_factory=dict)
    session_id: Optional[str] = None
    registry: Any = None

    def __post_init__(self) -> None:
        self.workspace = Path(self.workspace)
        if self.log is None:
            self.log = _noop_log()

    def service(self, name: str) -> Any:
        """Look up a capability-slot service (``fs``, ``shell``, ``llm`` …)."""

        if name not in self.services:
            raise ComponentError(
                ERR_COMPONENT_DEPENDENCY,
                message=f"service not available: {name}",
                field=f"services.{name}",
            )
        return self.services[name]

    def has_service(self, name: str) -> bool:
        return name in self.services


# ── entrypoint resolution ────────────────────────────────────────────────────
def _entrypoint_parts(manifest: ComponentManifest) -> List[str]:
    """Split ``component.py:build`` into ``["component.py", "build"]``."""

    entrypoint = getattr(manifest, "entrypoint", None)
    if not isinstance(entrypoint, str) or ":" not in entrypoint:
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"entrypoint must look like 'component.py:build', got {entrypoint!r}",
            field="entrypoint",
        )
    return entrypoint.rsplit(":", 1)


def resolve_entrypoint(manifest: ComponentManifest, component_dir: Path) -> Callable[..., Any]:
    """Import ``manifest.entrypoint`` relative to ``component_dir``.

    Returns the factory function (e.g. ``build``).  The module is imported
    through :func:`importlib.util.spec_from_file_location` so components do not
    have to be importable packages; a fresh module object is executed on every
    call, which keeps registry hot-reload simple.

    Raises ``ComponentError(ERR_COMPONENT_ENTRYPOINT)`` when the file is
    missing, escapes the component directory or cannot be imported.
    """

    relative_file, factory_name = _entrypoint_parts(manifest)
    component_dir = Path(component_dir).resolve()
    target = (component_dir / relative_file).resolve()

    try:
        target.relative_to(component_dir)
    except ValueError:
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"entrypoint file escapes the component directory: {relative_file}",
            field="entrypoint",
        ) from None

    if not target.is_file():
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"entrypoint file not found: {relative_file}",
            field="entrypoint",
        )

    safe_name = re.sub(r"[^A-Za-z0-9_]", "_", manifest.name)
    digest = hashlib.sha1(str(target).encode("utf-8")).hexdigest()[:10]
    module_name = f"_partner_component_{safe_name}_{digest}"

    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"cannot create import spec for {relative_file}",
            field="entrypoint",
        )

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(module_name, None)
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"import failed: {exc}",
            field="entrypoint",
            details={"exception": type(exc).__name__},
        ) from exc

    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise ComponentError(
            ERR_COMPONENT_ENTRYPOINT,
            message=f"factory function not found or not callable: {factory_name}",
            field="entrypoint",
        )
    return factory


__all__ = [
    "COMPONENT_KINDS",
    "SUPPORTED_API_VERSIONS",
    "ComponentContext",
    "ComponentManifest",
    "ComponentProtocol",
    "load_manifest",
    "resolve_entrypoint",
]
