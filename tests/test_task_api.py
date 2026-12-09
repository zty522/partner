from __future__ import annotations

from partner.kernel.tasks import TaskGraph, TaskRecord
from partner.orchestration.task_store import JsonTaskStore
from partner.web.app import create_app


def _seed(workspace) -> str:
    graph = TaskGraph.new("job_task_api_demo")
    graph.add(TaskRecord(task_id="t1", root_job_id=graph.root_job_id, kind="flow"))
    graph.refresh_readiness()
    JsonTaskStore(workspace).save_task_graph(graph)
    return graph.root_job_id


def test_tasks_list_and_detail(tmp_path):
    root_job_id = _seed(tmp_path)
    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()

    listed = client.get("/api/tasks?limit=5")
    assert listed.status_code == 200
    body = listed.get_json()
    assert any(row["root_job_id"] == root_job_id for row in body["graphs"])

    detail = client.get(f"/api/tasks/{root_job_id}")
    assert detail.status_code == 200
    graph = detail.get_json()
    assert graph["graph"]["root_job_id"] == root_job_id
    assert [task["task_id"] for task in graph["tasks"]] == ["t1"]
    assert graph["tasks"][0]["status"] == "ready"


def test_missing_graph_is_404(tmp_path):
    app = create_app(workspace_root=str(tmp_path))
    assert app.test_client().get("/api/tasks/job_does_not_exist").status_code == 404


def test_claim_requires_task_id(tmp_path):
    root_job_id = _seed(tmp_path)
    app = create_app(workspace_root=str(tmp_path))
    resp = app.test_client().post(f"/api/tasks/{root_job_id}/claim", json={})
    assert resp.status_code in (400, 403)
