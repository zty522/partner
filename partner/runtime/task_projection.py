"""Task-graph projection of a running Job (P2), extracted from EventWorker.

The Job stays the executor; its bound flow DAG (and the entry-decision plan) is
compiled into the durable task graph and reconciled from the persisted
``EventFlowState`` after every checkpoint.  Keeping these pure-ish helpers in
their own module shrinks ``event_worker.py`` and makes the projection testable
without an EventWorker instance.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("partner.runtime.task_projection")


def projection_nodes(definition: Any) -> tuple[list[dict[str, Any]], str]:
    """Return (flow_node rows, action node id) for a bound flow definition."""

    nodes = [
        {"node_id": node.node_id, "event_type": node.event_type,
         "depends_on": list(node.depends_on)}
        for node in definition.nodes
    ]
    action_node = next(
        (node.node_id for node in definition.nodes
         if node.event_type == "project.action_execute"), "")
    return nodes, action_node


def plan_steps(job: Any) -> list[str]:
    contract = getattr(job, "intent_contract", None)
    if not isinstance(contract, dict):
        return []
    return [str(step).strip() for step in (contract.get("precomputed_plan") or [])
            if str(step).strip()]


def compile_job_projection(bridge: Any, job: Any, definition: Any) -> int:
    """Compile the flow DAG + plan into the Job's task graph (idempotent)."""

    nodes, action_node = projection_nodes(definition)
    return bridge.ensure_flow_nodes(job, nodes, plan_steps=plan_steps(job),
                                    action_node_id=action_node)


def sync_job_projection(bridge: Any, job: Any, state: Any) -> int:
    """Reconcile the task graph with a persisted EventFlowState."""

    return bridge.sync_progress(job, state)


__all__ = ["compile_job_projection", "plan_steps", "projection_nodes",
           "sync_job_projection"]
