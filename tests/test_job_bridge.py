"""Tests for the Job -> task-graph bridge (task graph step 3)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from partner.kernel.jobs import JobRecord
from partner.orchestration.job_bridge import JobTaskBridge
from partner.orchestration.task_store import JsonTaskStore


def _job(**overrides):
    payload = dict(
        job_id="job_bridge_1",
        title="检查服务状态",
        request="检查 web 服务是否健康",
        route="enqueue_work",
        status="running",
        flow_type="project_iteration",
        flow_id="flow_abc",
        intent_contract={"mode": "project_iteration"},
    )
    payload.update(overrides)
    return JobRecord(**payload)


def test_seed_creates_a_flow_task(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    graph = bridge.seed(_job())
    assert graph is not None
    task = graph.get("job_bridge_1")
    assert task is not None
    assert task.kind == "flow"
    assert task.spec_ref == "project_iteration"
    assert task.status == "running"
    assert task.input["request"] == "检查 web 服务是否健康"


def test_seed_is_idempotent(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    first = bridge.seed(_job())
    second = bridge.seed(_job())
    assert first is not None and second is not None
    assert first.to_dict()["tasks"] == second.to_dict()["tasks"]
    assert len(list(JsonTaskStore(tmp_path).list_graphs())) == 1


def test_terminal_completed_marks_task_succeeded(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    bridge.seed(_job())
    graph = bridge.sync_terminal(_job(status="completed", finished_at="2026-12-09T00:00:00Z"))
    task = graph.get("job_bridge_1")
    assert task.status == "succeeded"
    assert task.output["status"] == "completed"
    assert task.finished_at


def test_terminal_failed_keeps_the_error(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    bridge.seed(_job())
    graph = bridge.sync_terminal(_job(status="failed", error="boom"))
    task = graph.get("job_bridge_1")
    assert task.status == "failed"
    assert task.error == "boom"


def test_terminal_without_seed_still_lands(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    graph = bridge.sync_terminal(_job(status="cancelled"))
    assert graph is not None
    assert graph.get("job_bridge_1").status == "cancelled"


def test_sync_after_terminal_is_a_noop(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    bridge.seed(_job())
    bridge.sync_terminal(_job(status="completed"))
    graph = bridge.sync_terminal(_job(status="failed", error="late"))
    assert graph.get("job_bridge_1").status == "succeeded"


def test_recover_requeues_expired_leases(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    bridge.seed(_job(status="queued"))
    store = JsonTaskStore(tmp_path)
    graph = store.load_task_graph("job_bridge_1")
    task = graph.get("job_bridge_1")
    task.status = "ready"
    task.budget = replace(task.budget, max_attempts=3)
    task.lease_expiry = 0.0
    store.save_task_graph(graph)
    lease = store.claim_task("job_bridge_1", "job_bridge_1", worker_id="w1", lease_seconds=1)
    assert lease is not None
    graph = store.load_task_graph("job_bridge_1")
    graph.get("job_bridge_1").lease_expiry = 0.0
    store.save_task_graph(graph)
    assert bridge.recover() == 1
    assert store.load_task_graph("job_bridge_1").get("job_bridge_1").status == "ready"


def test_summary_counts_graphs_and_ready(tmp_path: Path) -> None:
    bridge = JobTaskBridge(tmp_path)
    bridge.seed(_job())
    summary = bridge.summary()
    assert summary["graphs"] == 1
    assert summary["ready"] == 0
