"""Authoring-side Event Flow builders (Phase 4).

This is the only module that materialises flows from Python definitions.  It is
used by ``tools/export_flow_definitions.py`` to write
``partner/event_flows/definitions/*.json`` and by the parity test.  Runtime code
never imports it: the default registry loads the exported data.

Authoring workflow: edit a builder below (or in ``builtins``/``cycle``/…),
run ``python tools/export_flow_definitions.py``, commit the builder change and
the regenerated JSON together.
"""
from __future__ import annotations

from dataclasses import replace

from .registry import EventFlowRegistry


def builder_registry() -> EventFlowRegistry:
    """Registry assembled from the historical Python builders."""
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
    from .quick_action import DEFINITIONS as quick_action_definitions
    for definition in quick_action_definitions:
        registry.register(definition)
    from .entry import DEFINITIONS as entry_definitions
    for definition in entry_definitions:
        if definition.name in registry._flows:
            registry._flows[definition.name] = definition
            registry._versions[(definition.name, definition.version)] = definition
        else:
            registry.register(definition)
    from .research_brief import DEFINITIONS as research_brief_definitions
    for definition in research_brief_definitions:
        registry.register(definition)
    from .cycle import _improvement_flow_definitions
    for definition in _improvement_flow_definitions(local_learning=False):
        registry._versions[(definition.name, definition.version)] = definition
    # 1.6.0 was the last user-facing active-learning graph before the child
    # round version fix.  Preserve it for jobs pinned before a worker restart;
    # new jobs select 1.7.0 and children select 1.1.0.
    current_learning = registry.get('learning_improvement_cycle')
    registry._versions[(current_learning.name, '1.6.0')] = replace(
        current_learning, version='1.6.0')
    for definition in cycle_historical:
        registry._versions[(definition.name, definition.version)] = definition
    # Preserve the previous production graph for already pinned requests.
    # New requests use 2.1; old requests retain fail-stop action semantics.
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
        registry._versions[(historical.name, historical.version)] = historical
    return registry
