from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
from typing import Iterable
import json
import os

from partner.event_fabric.flows import EventFlowDefinition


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


def _builder_registry() -> "EventFlowRegistry":
    """Registry assembled from the historical Python builders.

    Phase 4 keeps the builders as the authoring source: every definition they
    register is exported to ``partner/event_flows/definitions/*.json`` and the
    default registry loads that data instead.  Set
    ``PARTNER_FLOWS_FROM_PYTHON=1`` to bypass the data form (used by the export
    tool and by the parity test).
    """
    from .builtins import DEFINITIONS, LEGACY_PRESENTATION_FLOWS
    registry = EventFlowRegistry(DEFINITIONS)
    from .research_explain import DEFINITIONS as explain_definitions
    for definition in explain_definitions:
        registry.register(definition)
    from .research_explain import RESEARCH_EXPLAIN_V1_0
    if RESEARCH_EXPLAIN_V1_0 is not None:
        registry._versions[(RESEARCH_EXPLAIN_V1_0.name, RESEARCH_EXPLAIN_V1_0.version)] = RESEARCH_EXPLAIN_V1_0
    from .benchmark import DEFINITIONS as benchmark_definitions
    for definition in benchmark_definitions:
        registry.register(definition)
    # partner_loop_bench_subject 已删除（全仓零引用）：checkpoint/candidate 事件保留，
    # 但注册表不再暴露这个死 flow。
    from .v4_benchmark import DEFINITIONS as v4_benchmark_definitions
    for definition in v4_benchmark_definitions:
        registry.register(definition)
    from .v5_research import DEFINITIONS as v5_research_definitions
    for definition in v5_research_definitions:
        registry.register(definition)
    from .benchmark import BENCHMARK_SUBJECT_V1, BENCHMARK_SUBJECT_V1_1
    for historical in (BENCHMARK_SUBJECT_V1, BENCHMARK_SUBJECT_V1_1):
        registry._versions[(historical.name, historical.version)] = historical
    from .cycle import DEFINITIONS as cycle_definitions, HISTORICAL as cycle_historical
    for definition in cycle_definitions:
        registry.register(definition)
    from .cycle import _improvement_flow_definitions
    for definition in _improvement_flow_definitions(local_learning=False):
        registry._versions[(definition.name,definition.version)] = definition
    # 1.6.0 was the last user-facing active-learning graph before the child
    # round version fix.  Preserve it for jobs pinned before a worker restart;
    # new jobs select 1.7.0 and children select 1.1.0.
    from dataclasses import replace as _replace
    current_learning = registry.get('learning_improvement_cycle')
    registry._versions[(current_learning.name, '1.6.0')] = _replace(
        current_learning, version='1.6.0')
    for definition in cycle_historical:
        registry._versions[(definition.name, definition.version)] = definition
    # Preserve the previous production graph for already pinned requests.
    # New requests use 2.1; old requests retain fail-stop action semantics.
    from dataclasses import replace
    current = next(f for f in LEGACY_PRESENTATION_FLOWS if f.name == "project_iteration")
    previous_nodes = tuple(replace(node, depends_on=('route',)) if node.node_id == 'notify' else node
                           for node in current.nodes if node.node_id != 'continuation')
    previous = replace(current, version='2.1.0', nodes=previous_nodes)
    registry._versions[(previous.name, previous.version)] = previous
    old = replace(previous, version="2.0.0", nodes=tuple(
        replace(node, continue_on_failure=False) for node in previous.nodes))
    registry._versions[(old.name, old.version)] = old
    current = next(f for f in LEGACY_PRESENTATION_FLOWS if f.name == 'new_project')
    old_nodes = tuple(
        replace(node, depends_on=('init',)) if node.node_id == 'notify' else
        replace(node, node_id='route') if node.node_id == 'channel' else
        replace(node, depends_on=('route',)) if node.node_id == 'send' else node
        for node in current.nodes if node.node_id not in {'route', 'continuation'})
    old = replace(current, version='1.0.0', nodes=old_nodes)
    registry._versions[(old.name, old.version)] = old
    for historical in LEGACY_PRESENTATION_FLOWS:
        registry._versions[(historical.name,historical.version)] = historical
    return registry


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


def build_flow_registry(workspace: str | None = None) -> EventFlowRegistry:
    """Build the flow registry.

    Default: load the data form under ``partner/event_flows/definitions/``.
    ``PARTNER_FLOWS_FROM_PYTHON=1`` keeps the legacy builder path available for
    authoring and for ``tools/export_flow_definitions.py``.
    """
    if os.environ.get("PARTNER_FLOWS_FROM_PYTHON") == "1":
        registry = _builder_registry()
    else:
        registry = _data_registry()
    _load_orchestrated(registry, workspace)
    return registry
