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

from .layers import apply_layers
from .rows import CompositionError, PluginRow
from .runtime import ENV_COMPOSITION, Composition

__all__ = ["Composition", "CompositionError", "ENV_COMPOSITION", "PluginRow",
           "apply_layers"]
