"""Regression (2026-12-10): task projection helpers are a standalone module."""
from __future__ import annotations

from types import SimpleNamespace

from partner.runtime.task_projection import (
    compile_job_projection,
    plan_steps,
    projection_nodes,
    sync_job_projection,
)


class _Node:
    def __init__(self, node_id, event_type, depends_on=()):
        self.node_id = node_id
        self.event_type = event_type
        self.depends_on = tuple(depends_on)


class _Bridge:
    def __init__(self):
        self.calls = []

    def ensure_flow_nodes(self, job, nodes, *, plan_steps=(), action_node_id=""):
        self.calls.append(("compile", nodes, list(plan_steps), action_node_id))
        return len(nodes) + len(plan_steps)

    def sync_progress(self, job, state):
        self.calls.append(("sync", state))
        return 2


def test_projection_nodes_and_plan_steps():
    definition = SimpleNamespace(nodes=[
        _Node("inspect", "project.state_inspect"),
        _Node("execute", "project.action_execute", ("inspect",)),
    ])
    nodes, action = projection_nodes(definition)
    assert action == "execute"
    assert nodes[1]["depends_on"] == ["inspect"]

    job = SimpleNamespace(intent_contract={"precomputed_plan": ["a", " ", "b"]})
    assert plan_steps(job) == ["a", "b"]
    assert plan_steps(SimpleNamespace(intent_contract=None)) == []


def test_compile_and_sync_go_through_bridge():
    bridge = _Bridge()
    definition = SimpleNamespace(nodes=[_Node("execute", "project.action_execute")])
    job = SimpleNamespace(intent_contract={"precomputed_plan": ["step"]})
    assert compile_job_projection(bridge, job, definition) == 2
    assert bridge.calls[0][0] == "compile"
    assert bridge.calls[0][3] == "execute"
    state = SimpleNamespace(completed_node_ids=[])
    assert sync_job_projection(bridge, job, state) == 2
    assert bridge.calls[-1][0] == "sync"
