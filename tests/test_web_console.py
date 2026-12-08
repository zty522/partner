"""Console read-API tests: every page must be backed by real workspace data.

These cover the 2026-12-08 fix where /api/projects, /api/artifacts,
/api/evolution/runs, /api/learning/sources and /api/config returned empty
payloads even though the workspace contained data.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200, session.data
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def test_projects_fall_back_to_workspace_directories(web):
    brief = web.workspace / "projects" / "demo_project" / "project_brief.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("Demo project brief\nmore text\n", encoding="utf-8")

    response = web.client.get("/api/projects")
    assert response.status_code == 200, response.data
    projects = response.get_json()["projects"]
    assert [p["project_id"] for p in projects] == ["demo_project"]
    assert projects[0]["status"] == "active"
    assert projects[0]["summary"].startswith("Demo project brief")


def test_artifacts_list_discovers_and_is_idempotent(web):
    work = web.workspace / "state" / "event_runtime" / "work" / "job_demo" / "flows"
    work.mkdir(parents=True)
    report = work / "final_report.pdf"
    report.write_bytes(b"%PDF-1.4 demo")
    (work / "notes.md").write_text("# summary\n", encoding="utf-8")

    first = web.client.get("/api/artifacts?limit=50")
    assert first.status_code == 200, first.data
    items = first.get_json()["artifacts"]
    kinds = {item["type"] for item in items}
    assert "report_pdf" in kinds
    assert len([item for item in items if item["path"].endswith("final_report.pdf")]) == 1

    second = web.client.get("/api/artifacts?limit=50")
    assert second.status_code == 200, second.data
    assert len(second.get_json()["artifacts"]) == len(items)


def test_evolution_runs_fall_back_to_regression_records(web):
    job_dir = web.workspace / "state" / "evolution_regression" / "job_regression_01"
    job_dir.mkdir(parents=True)
    (job_dir / "regression_job.json").write_text(
        json.dumps({"job_id": "job_regression_01", "status": "failed",
                    "reason": "candidate rejected"}), encoding="utf-8")

    response = web.client.get("/api/evolution/runs?limit=10")
    assert response.status_code == 200, response.data
    runs = response.get_json()["runs"]
    assert len(runs) == 1
    assert runs[0]["run_id"] == "job_regression_01"
    assert runs[0]["protocol_id"] == "evolution_regression"
    assert runs[0]["state"] == "failed"


def test_learning_sources_reads_workspace_manifest(web):
    manifest = web.workspace / "docs" / "dependencies" / "external_sources.yaml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "sources:\n  - id: demo\n    title: Demo source\n    url: https://example.org\n",
        encoding="utf-8")

    response = web.client.get("/api/learning/sources")
    assert response.status_code == 200, response.data
    sources = response.get_json()["sources"]
    assert sources and sources[0]["id"] == "demo"


def test_config_reports_single_fixed_instance(web):
    response = web.client.get("/api/config")
    assert response.status_code == 200, response.data
    payload = response.get_json()
    assert payload["mode"] == "single-process"
    assert [row["instance_id"] for row in payload["instances"]] == ["01"]
