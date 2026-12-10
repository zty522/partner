"""Named composition profiles: bundles + ordered patch layers.

Profiles are the only place that decides *what to install* (not runtime knobs
such as executor concurrency or credentials, which live in workspace config):

- ``web``: base + web-app
- ``desktop``: base + web-app + desktop-shell
- ``remote``: base + web-app + remote-client
- ``headless``: base only (automation/SDK-like entry)

A profile may append inline patch layers; callers can append more layers
(``--patch`` overlay).  Layers only touch rows by stable id.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from .bundles import bundle_rows
from .layers import apply_layers
from .rows import CompositionError, PluginRow

PROFILES: Dict[str, Dict[str, Any]] = {
    "web": {"bundles": ["base", "web-app"], "patch": []},
    "desktop": {"bundles": ["base", "web-app", "desktop-shell"], "patch": []},
    "remote": {"bundles": ["base", "web-app", "remote-client"], "patch": []},
    "headless": {"bundles": ["base"], "patch": []},
}


def load_profile(name: str, *, extra_layers: Iterable[Dict[str, Any]] = ()) -> Tuple[List[PluginRow], List[Dict[str, Any]], List[str]]:
    """Return (rows, applied-layer log, bundle ids) for a profile + overlays."""

    key = str(name or "").strip()
    if key not in PROFILES:
        raise CompositionError(f"unknown profile {key!r}; known: {sorted(PROFILES)}")
    profile = PROFILES[key]
    rows: List[PluginRow] = []
    seen: set[str] = set()
    for bundle_id in profile.get("bundles") or []:
        for payload in bundle_rows(str(bundle_id)):
            row = PluginRow.from_dict(payload)
            if row.id in seen:
                raise CompositionError(f"duplicate row id from bundles: {row.id!r}")
            seen.add(row.id)
            rows.append(row)
    layers: List[Dict[str, Any]] = list(profile.get("patch") or [])
    layers.extend(dict(layer) for layer in extra_layers)
    applied: List[Dict[str, Any]] = []
    if layers:
        rows, applied = apply_layers(rows, layers)
    return rows, applied, list(profile.get("bundles") or [])


def profile_names() -> List[str]:
    return sorted(PROFILES)


__all__ = ["PROFILES", "load_profile", "profile_names"]
