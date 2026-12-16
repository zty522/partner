"""Canonical executable Event definitions.

Markdown playbooks formerly stored below this directory are legacy flow
descriptions.  New runtime capabilities are Python definitions with typed
contracts and explicit registration here.
"""
from __future__ import annotations

import importlib

from partner.event_fabric.catalog import EventDefinition


def builtin_definitions() -> list[EventDefinition]:
    from partner.events.orchestration import DEFINITIONS as orchestration
    from partner.events.interaction import DEFINITIONS as interaction
    from partner.events.entry import DEFINITIONS as entry
    from partner.events.memory import DEFINITIONS as memory
    from partner.events.decision import DEFINITIONS as decision
    from partner.events.report.presentation import DEFINITIONS as presentation
    from partner.events.project import DEFINITIONS as project
    from partner.events.research.active_learning import DEFINITIONS as active_learning
    from partner.events.improvement.self_evolution import DEFINITIONS as self_evolution
    from partner.events.delivery import DEFINITIONS as delivery
    from partner.events.report.figure_assets import DEFINITIONS as figure_assets
    from partner.events.cross_cutting import DEFINITIONS as cross_cutting
    from partner.events.improvement.evolution_pipeline import DEFINITIONS as evolution_pipeline
    from partner.events.pre_iteration_reflect import DEFINITIONS as pre_iteration_reflect
    from partner.events.emit_progress import DEFINITIONS as emit_progress
    from partner.events.cycle import DEFINITIONS as cycle
    from partner.events.improvement.autonomous_evolution import DEFINITIONS as autonomous_evolution
    from partner.events.improvement.improvement import DEFINITIONS as improvement
    from partner.events.research.local_learning import DEFINITIONS as local_learning
    from partner.events.acceptance import DEFINITIONS as acceptance
    from partner.events.commitment import DEFINITIONS as commitment
    from partner.events.core_v1 import DEFINITIONS as core_v1
    from partner.events.research.benchmark import DEFINITIONS as benchmark
    from partner.events.improvement.candidate import DEFINITIONS as candidate
    from partner.events.loop_bench import DEFINITIONS as loop_bench
    from partner.events.research.v4_benchmark import DEFINITIONS as v4_benchmark
    from partner.events.research.v5_research import DEFINITIONS as v5_research
    from partner.events.improvement.meta_cycle import DEFINITIONS as meta_cycle
    from partner.events.improvement.long_run_controller import long_run_controller_event
    from partner.events.report.pdf_fact_adjudicator import pdf_fact_adjudicator_event
    from partner.events.research.corpus_eligibility import corpus_eligibility_event
    from partner.events.improvement.learning_source_recovery import learning_source_recovery_event
    from partner.events.improvement.evolution_candidate_merger import evolution_candidate_merger_event
    from partner.events.fair_scheduler import fair_scheduler_event
    from partner.events.token_aggregator import token_aggregator_event
    from partner.events.model_service_adapter import model_service_adapter_event
    from partner.events.report.pdf_five_section import pdf_five_section_event
    from partner.events.message_sanitizer import message_sanitize_event
    from partner.events.improvement.system_evolution import DEFINITIONS as system_evolution
    from partner.events.research.supervision import DEFINITIONS as supervision
    from partner.events.notes import DEFINITIONS as notes
    from partner.events.research.research_explain import DEFINITIONS as research_explain
    from partner.events.research.knowledge import DEFINITIONS as rsi_knowledge
    # Protocol-evolve v2: review.* + protocol.version.promoted (P2).
    from partner.events.review import DEFINITIONS as review
    return [*orchestration, *interaction, *entry, *memory, *decision, *presentation, *project,
            *active_learning, *self_evolution, *delivery,
            *figure_assets, *cross_cutting, *evolution_pipeline,
            *pre_iteration_reflect, *cycle, *autonomous_evolution,
            *emit_progress,
            *improvement, *acceptance, *local_learning, *commitment, *core_v1,
            *benchmark, *candidate, *loop_bench, *v4_benchmark, *v5_research,
            *meta_cycle, *system_evolution, *supervision, *notes,
            *research_explain, *rsi_knowledge, *review,
            long_run_controller_event, pdf_fact_adjudicator_event,
            corpus_eligibility_event, learning_source_recovery_event,
            evolution_candidate_merger_event, fair_scheduler_event,
            token_aggregator_event, model_service_adapter_event,
            pdf_five_section_event,
            message_sanitize_event]


__all__ = ["builtin_definitions"]
