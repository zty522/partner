"""Component protocol v1 (``partner.agent``).

The package is intentionally named ``agent`` (the protocol lives in the
"agent kernel"), not to be confused with the legacy ``partner.agents`` agent
registry.

Public surface::

    load_manifest(path) -> ComponentManifest
    resolve_entrypoint(manifest, component_dir) -> factory
    ComponentContext(workspace, ...)
    ComponentRegistry(workspace).discover().start_all()
"""

from __future__ import annotations

from .component import (
    COMPONENT_KINDS,
    SUPPORTED_API_VERSIONS,
    ComponentContext,
    ComponentManifest,
    ComponentProtocol,
    load_manifest,
    resolve_entrypoint,
)
from .errors import (
    ERR_COMPONENT_API_VERSION,
    ERR_COMPONENT_DEPENDENCY,
    ERR_COMPONENT_DUPLICATE,
    ERR_COMPONENT_ENTRYPOINT,
    ERR_COMPONENT_MANIFEST,
    ERR_COMPONENT_START,
    ERROR_CODES,
    ComponentError,
)
from .registry import (
    ALLOWED_REQUIRE_KEYS,
    DEFAULT_COMPONENT_ROOT,
    ComponentInfo,
    ComponentRegistry,
    LoadedComponent,
)

__all__ = [
    "ALLOWED_REQUIRE_KEYS",
    "COMPONENT_KINDS",
    "ComponentContext",
    "ComponentError",
    "ComponentInfo",
    "ComponentManifest",
    "ComponentProtocol",
    "ComponentRegistry",
    "DEFAULT_COMPONENT_ROOT",
    "ERR_COMPONENT_API_VERSION",
    "ERR_COMPONENT_DEPENDENCY",
    "ERR_COMPONENT_DUPLICATE",
    "ERR_COMPONENT_ENTRYPOINT",
    "ERR_COMPONENT_MANIFEST",
    "ERR_COMPONENT_START",
    "ERROR_CODES",
    "LoadedComponent",
    "SUPPORTED_API_VERSIONS",
    "load_manifest",
    "resolve_entrypoint",
]
