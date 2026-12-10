"""Declarative composition for partner (profile + patch layers + plugin rows).

The composition root can build its provider table from data:

    composition = Composition.default(workspace)
    composition.start()
    composition.bind_into(providers)

See ``rows``/``layers`` for the data model and ``runtime`` for lifecycle, isolate,
provide-binding and HMR.  ``config/composition.json`` is absent in normal
deployments, in which case this layer is a no-op.
"""
from __future__ import annotations

from .bundles import BUNDLES, bundle_rows
from .dump_config import dump_config
from .layers import apply_layers
from .profiles import PROFILES, load_profile, profile_names
from .rows import CompositionError, PluginRow
from .runtime import ENV_COMPOSITION, ENV_PROFILE, Composition

__all__ = ["BUNDLES", "Composition", "CompositionError", "ENV_COMPOSITION",
           "ENV_PROFILE", "PROFILES", "PluginRow", "apply_layers", "bundle_rows",
           "dump_config", "load_profile", "profile_names"]
