from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
from typing import Iterable
import json
import os

from partner.event_fabric.flows import EventFlowDefinition


#: Protocol-evolve v2 flows are data-only (no legacy Python authoring module).
#: The default registry loads them from ``definitions/index.json``; the helper
#: below makes sure they stay registered when the legacy
#: ``PARTNER_FLOWS_FROM_PYTHON=1`` path is selected.
REVIEW_FLOW_NAMES: tuple[str, ...] = (
    "review_candidate",
    "review_label_gate",
    "review_contract",
    "review_promote",
    "review_reval",
    "review_check_proposal",
)


class EventFlowRegistry:
    def __init__(self, definitions: Iterable[EventFlowDefinition] = ()):
        self._flows: dict[str, EventFlowDefinition] = {}
        self._versions: dict[tuple[str, str], EventFlowDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: EventFlowDefinition) -> None:
        if definition.name in self._flows:
            raise ValueError(f"duplicate Event Flow: {definition.name}")
        node_ids = [node.node_id for node in definition.nodes]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError(f"duplicate node in Event Flow: {definition.name}")
        if not node_ids:
            raise ValueError(f"empty Event Flow: {definition.name}")
        known = set(node_ids)
        for node in definition.nodes:
            missing = set(node.depends_on) - known
            if missing:
                raise ValueError(f"unknown dependency in {definition.name}: {sorted(missing)}")
        # Reject cycles and unreachable nodes so a flow can never be
        # created with no legal start point (empty ready_node_ids).
        roots = [n for n in node_ids if not dict((x.node_id, x.depends_on) for x in definition.nodes)[n]]
        if not roots:
            raise ValueError(f"cyclic or sourceless Event Flow: {definition.name} (no root node)")
        # Topological reachability check.
        deps = {node.node_id: list(node.depends_on) for node in definition.nodes}
        seen = set()
        visiting = set()
        def visit(nid):
            if nid in seen:
                return
            if nid in visiting:
                raise ValueError(f"cycle detected in {definition.name} at {nid}")
            visiting.add(nid)
            for d in deps.get(nid, []):
                visit(d)
            visiting.discard(nid)
            seen.add(nid)
        for nid in node_ids:
            visit(nid)
        unreachable = set(node_ids) - seen
        if unreachable:
            raise ValueError(f"unreachable nodes in {definition.name}: {sorted(unreachable)}")
        self._flows[definition.name] = definition
        self._versions[(definition.name, definition.version)] = definition

    def get(self, name: str, *, version: str = "") -> EventFlowDefinition:
        if version:
            return self._versions[(name, version)]
        return self._flows[name]

    def names(self) -> list[str]:
        return sorted(self._flows)

    @property
    def version(self) -> str:
        rows = [asdict(self._flows[name]) for name in self.names()]
        body = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(body.encode("utf-8")).hexdigest()[:16]


def _data_registry() -> EventFlowRegistry:
    from .loader import load_flow_definitions

    active, versions = load_flow_definitions()
    registry = EventFlowRegistry()
    for name in sorted(active):
        registry.register(active[name])
    for key, definition in versions.items():
        registry._versions.setdefault(key, definition)
    return registry


def _load_orchestrated(registry: EventFlowRegistry, workspace: str | None) -> None:
    # Durable soft-orchestration output: definitions written by a running
    # orchestrator (state/event_flows/orchestrated/*.json) are loaded back so a
    # restarted worker or a later job can reuse the LLM-designed graph.
    # A brand-new flow name becomes a first-class flow; an orchestrated version
    # of a known flow is pinned under its explicit version.
    _workspace = workspace or os.environ.get("PARTNER_WORKSPACE") or ""
    if not _workspace:
        return
    try:
        from partner.event_fabric.flows import EventFlowStore
        store = EventFlowStore(_workspace)
        for definition in store.load_orchestrated():
            if definition.name in registry._flows:
                registry._versions[(definition.name, definition.version)] = definition
            else:
                registry.register(definition)
    except Exception:  # noqa: BLE001
        pass


def _ensure_review_flows(registry: EventFlowRegistry) -> None:
    """Merge the data-only review flows into a Python-authored registry.

    The default registry already loads every active definition from
    ``definitions/index.json``; the legacy authoring path only knows its Python
    definitions, so review.* flows would be missing there.  Loading them from
    the committed data keeps both modes consistent.  Failures are ignored: a
    canary ``PARTNER_FLOWS_DIR`` that intentionally omits review flows must not
    break the registry.
    """

    try:
        from .loader import load_flow_definitions

        active, versions = load_flow_definitions()
    except Exception:  # noqa: BLE001 - registry construction must stay resilient
        return
    for name in REVIEW_FLOW_NAMES:
        definition = active.get(name)
        if definition is None or name in registry._flows:
            continue
        try:
            registry.register(definition)
        except Exception:  # noqa: BLE001
            continue
    for (name, version), definition in versions.items():
        if name in REVIEW_FLOW_NAMES:
            registry._versions.setdefault((name, version), definition)


def build_flow_registry(workspace: str | None = None) -> EventFlowRegistry:
    """Build the flow registry.

    Default: load the data form under ``partner/event_flows/definitions/``.
    ``PARTNER_FLOWS_FROM_PYTHON=1`` is the authoring path: it imports
    ``partner.event_flows.builders`` (only the exporter and the parity test use
    it) and rebuilds the registry from Python definitions.
    """
    if os.environ.get("PARTNER_FLOWS_FROM_PYTHON") == "1":
        from .builders import builder_registry
        registry = builder_registry()
        _ensure_review_flows(registry)
    else:
        registry = _data_registry()
    _load_orchestrated(registry, workspace)
    return registry
