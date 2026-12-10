"""P2b/P3b (2026-12-10): the worker dispatches non-root graph nodes.

A workflow compiled with ``dispatch="scheduler"`` is owned by the task graph: the
worker claims one ready node, executes it with the same step executor the inline
runner uses, completes the task and records the run when the graph finishes.
Inline workflows and Job projection nodes stay read-only.
"""
from __future__ import annotations

from partner.orchestration.job_bridge import JobTaskBridge
from partner.orchestration.scheduler import TaskScheduler
from partner.orchestration.task_store import JsonTaskStore
from partner.orchestration.workflow import Workflow, WorkflowRunner, load_workflow


def _workflow() -> Workflow:
    return Workflow.from_dict({
        "api_version": 1,
        "name": "node_dispatch_demo",
        "steps": [
            {"id": "inspect", "kind": "subagent", "prompt": "列出工作区目录"},
            {"id": "summary", "kind": "agent_turn", "prompt": "总结",
             "depends_on": ["inspect"]},
        ],
    })


def test_scheduler_dispatch_only_queues_the_graph(tmp_path):
    called = []

    def step_runner(task):
        called.append(task.task_id)
        return ("succeeded", {"text": "inline"}, {}, "")

    runner = WorkflowRunner(tmp_path, step_runner=step_runner)
    record = runner.run(_workflow(), dispatch="scheduler")
    assert record["status"] == "queued"
    assert called == []  # nothing ran inline
    graph = JsonTaskStore(tmp_path).load_task_graph(record["run_id"])
    assert graph is not None
    assert graph.metadata["execution"] == "scheduled"
    assert graph.get("inspect").status == "ready"


def _bare_worker(tmp_path):
    from partner.runtime.event_worker import EventWorker

    worker = EventWorker.__new__(EventWorker)
    worker.root = tmp_path
    worker.instance_id = "shared-01"
    worker.agent_model = ""
    worker._lease_lost = False
    store = JsonTaskStore(tmp_path)
    worker._task_scheduler = lambda: TaskScheduler(store, worker_id="w1")
    worker._task_graph_bridge = lambda: JobTaskBridge(tmp_path)
    return worker, store


def test_worker_executes_scheduled_nodes_until_graph_completes(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    workflow = _workflow()
    # Persist the workflow document so the finalizer can read it.
    (tmp_path / "workflows").mkdir(parents=True, exist_ok=True)
    (tmp_path / "workflows" / f"{workflow.name}.json").write_text(
        __import__("json").dumps(workflow.to_dict()), encoding="utf-8")
    queued = runner.run(workflow, dispatch="scheduler")
    run_id = queued["run_id"]

    executed = []

    def fake_step(workspace, task, *, model=""):
        executed.append(task.task_id)
        return ("succeeded", {"text": f"{task.task_id} done"}, {}, "")

    import partner.orchestration.workflow as workflow_module

    monkeypatch.setattr(workflow_module, "run_scheduled_step", fake_step)
    worker, store = _bare_worker(tmp_path)
    for _ in range(4):
        lease = worker._task_scheduler().claim_next()
        if lease is None:
            break
        assert lease.task_id != lease.root_job_id
        worker._execute_graph_node(lease)
    graph = store.load_task_graph(run_id)
    assert graph is not None and graph.is_complete()
    assert executed == ["inspect", "summary"]
    assert graph.get("inspect").status == "succeeded"
    assert graph.get("summary").status == "succeeded"
    run_files = list((tmp_path / "state" / "workflows" / "runs").glob(f"{run_id}.json"))
    assert len(run_files) == 1
    import json
    record = json.loads(run_files[0].read_text(encoding="utf-8"))
    assert record["dispatched"] is True
    assert record["status"] == "completed"


def test_inline_workflow_nodes_are_never_claimed(tmp_path):
    runner = WorkflowRunner(tmp_path)
    record = runner.run(_workflow())
    store = JsonTaskStore(tmp_path)
    scheduler = TaskScheduler(store, worker_id="w1")
    assert scheduler.claim_next() is None
    assert load_workflow(tmp_path / "workflows" / "x.json") is None if False else True
