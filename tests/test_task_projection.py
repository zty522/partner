"""P2 (2026-12-09): one Job is a real multi-node DAG projection.

The Job stays the executor; the bound flow definition and the bounded action's
plan steps are compiled into the durable task graph and reconciled from the
persisted EventFlowState.  The worker only ever claims the root (mirror) task,
so a projection node can never be executed on its own.
"""
from __future__ import annotations

from types import SimpleNamespace

from partner.kernel import TaskGraph
from partner.orchestration.job_bridge import JobTaskBridge
from partner.orchestration.scheduler import TaskScheduler

FLOW_NODES = [
    {"node_id": "understand", "event_type": "interaction.intent_synthesize", "depends_on": []},
    {"node_id": "inspect", "event_type": "project.state_inspect", "depends_on": ["understand"]},
    {"node_id": "plan", "event_type": "project.plan_propose", "depends_on": ["understand", "inspect"]},
    {"node_id": "execute", "event_type": "project.action_execute", "depends_on": ["plan"]},
    {"node_id": "send", "event_type": "delivery.send_text", "depends_on": ["execute"]},
]
PLAN = ["读取工作区根目录", "列出前 5 个条目", "落盘并回读校验"]


def _job(job_id: str = "job_proj", status: str = "running") -> SimpleNamespace:
    return SimpleNamespace(
        job_id=job_id, status=status, route="", flow_type="quick_action",
        title="列目录", request="列出前 5 个条目", project_id="",
        report_policy="none", intent_contract={"precomputed_plan": list(PLAN)},
        priority=50, lease_owner="", lease_expiry=0.0, fencing_token=0,
        revision=0, created_at="", updated_at="", started_at="", finished_at="",
        error="", flow_id="flow_x", flow_version="1.0.0", message_id="",
    )


def _graph(job_id: str = "job_proj") -> TaskGraph:
    return TaskGraph.from_job_record(_job(job_id))


def test_add_projection_builds_flow_dag_and_plan_chain():
    graph = _graph()
    added = graph.add_projection(FLOW_NODES, plan_steps=PLAN, action_node_id="execute")
    assert len(added) == len(FLOW_NODES) + len(PLAN)
    understand = graph.get("job_proj:understand")
    inspect = graph.get("job_proj:inspect")
    assert inspect.depends_on == ["job_proj:understand"]
    assert graph.get("job_proj:plan").depends_on == ["job_proj:understand", "job_proj:inspect"]
    first_step = graph.get("job_proj:execute:step1")
    second_step = graph.get("job_proj:execute:step2")
    assert first_step.depends_on == []
    assert second_step.depends_on == ["job_proj:execute:step1"]
    assert first_step.metadata["projection"] == "plan_step"
    assert first_step.title == PLAN[0]
    # Idempotent: re-compiling adds nothing.
    assert graph.add_projection(FLOW_NODES, plan_steps=PLAN, action_node_id="execute") == []


def test_projection_nodes_do_not_execute_with_root_claim():
    graph = TaskGraph.from_job_record(_job("job_proj", status="queued"))
    graph.add_projection(FLOW_NODES, plan_steps=PLAN, action_node_id="execute")
    graph.refresh_readiness()
    # Leaf flow node and first plan step are ready, but they are projections.
    assert graph.get("job_proj:execute").status in {"blocked", "ready", "pending"}
    seen = []

    class _Store:
        def list_ready_tasks(self, limit=20):
            return list(graph.ready_tasks())

        def claim_task(self, root_job_id, task_id, *, worker_id, lease_seconds=120.0):
            task = graph.get(task_id)
            if task.status != "ready":
                return None
            task.transition("running")
            seen.append(task_id)
            return task

    scheduler = TaskScheduler(_Store(), worker_id="w1")
    lease = scheduler.claim_next(root_only=True)
    assert lease is not None
    assert lease.task_id == "job_proj"  # the root mirror, never a projection node
    assert all(task_id == "job_proj" for task_id in seen)


def test_rollup_ignores_projection_skips():
    graph = _graph()
    graph.add_projection(FLOW_NODES, plan_steps=PLAN, action_node_id="execute")
    root = graph.get("job_proj")
    root.transition("running")
    root.transition("succeeded")
    assert graph.cascade_projection(status="skipped")
    assert graph.rollup_status() == "completed"


def _bridge(tmp_path) -> JobTaskBridge:
    return JobTaskBridge(tmp_path)


def test_bridge_compiles_and_syncs_progress(tmp_path):
    job = _job()
    bridge = _bridge(tmp_path)
    assert bridge.ensure_flow_nodes(
        job, FLOW_NODES, plan_steps=PLAN, action_node_id="execute") == len(FLOW_NODES) + len(PLAN)
    # Re-running is idempotent.
    assert bridge.ensure_flow_nodes(
        job, FLOW_NODES, plan_steps=PLAN, action_node_id="execute") == 0

    state = SimpleNamespace(
        completed_node_ids=["understand", "inspect", "plan", "execute"],
        failed_node_ids=[], skipped_node_ids=[], ready_node_ids=["send"],
    )
    assert bridge.sync_progress(job, state) > 0
    graph = bridge.graph_for("job_proj")
    assert graph.get("job_proj:understand").status == "succeeded"
    assert graph.get("job_proj:execute").status == "succeeded"
    assert graph.get("job_proj:execute:step1").status == "succeeded"
    assert graph.get("job_proj:execute:step3").status == "succeeded"
    # The root mirror is untouched by the projection.
    assert graph.get("job_proj").status == "running"


def test_bridge_closes_leftover_projection_on_terminal(tmp_path):
    job = _job()
    bridge = _bridge(tmp_path)
    bridge.ensure_flow_nodes(job, FLOW_NODES, plan_steps=PLAN, action_node_id="execute")
    assert bridge.finish_projection(job, status="skipped") > 0
    graph = bridge.graph_for("job_proj")
    for task in graph.tasks.values():
        if (task.metadata or {}).get("projection"):
            assert task.status == "skipped"


def test_bridge_degrades_when_graph_missing(tmp_path):
    job = _job("job_absent")
    bridge = _bridge(tmp_path)
    assert bridge.sync_progress(job, SimpleNamespace()) == 0
    assert bridge.finish_projection(job) == 0


def test_bridge_repairs_terminal_job_graph(tmp_path):
    """Startup reconciliation: a terminal Job must not leave tasks running."""

    job = _job("job_stale", status="running")
    bridge = _bridge(tmp_path)
    bridge.seed(job)
    bridge.ensure_flow_nodes(job, FLOW_NODES, plan_steps=PLAN, action_node_id="execute")
    assert bridge.graph_for("job_stale").get("job_stale").status == "running"

    terminal = dict(vars(_job("job_stale", status="completed")))
    assert bridge.repair_terminal_job(terminal) is True
    graph = bridge.graph_for("job_stale")
    assert graph.get("job_stale").status == "succeeded"
    assert all(task.status in {"skipped", "succeeded"}
               for task in graph.tasks.values())
    # Idempotent: a second repair does nothing.
    assert bridge.repair_terminal_job(terminal) is False
    # A still-running Job is left alone.
    assert bridge.repair_terminal_job(dict(vars(_job("job_stale", status="running")))) is False


def test_isolated_evaluator_accepts_existing_test_trees():
    from partner.runtime.matched_execution import test_path_allowed

    assert test_path_allowed("tests/test_message_closing_summary.py")
    assert test_path_allowed("benchmark/candidates/test_x.py::test_case")
    assert not test_path_allowed("partner/quality/dod.py")
    assert not test_path_allowed("docs/test_x.py")
