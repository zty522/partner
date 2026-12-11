"""runtime_status must not NameError on prior jobs/artifacts."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace


def test_runtime_status_with_prior_job_does_not_nameerror(tmp_path, monkeypatch):
    from partner.runtime import status_context

    flow = {
        "flow_id": "flow_prior",
        "status": "running",
        "node_outputs": {"execute": {"summary": "ok"}},
        "completed_node_ids": ["execute"],
    }
    (tmp_path / "state/event_flows").mkdir(parents=True)
    (tmp_path / "state/event_flows/flow_prior.json").write_text(
        json.dumps(flow), encoding="utf-8")
    monkeypatch.setattr(
        "partner.kernel.storage.job_records",
        lambda root, project_id=None, limit=50: [{
            "job_id": "job_prior", "project_id": "p", "instance_id": "01",
            "intake_instance_id": "01", "flow_id": "flow_prior",
            "flow_type": "project_iteration", "status": "running",
            "current_event_id": "execute", "created_at": "2026-12-11T00:00:00",
            "request": "prior work",
        }])
    result = status_context.runtime_status(
        SimpleNamespace(workspace=str(tmp_path), project_id="p",
                        instance_id="01", job_id="job_current"), {})
    assert result["source"] == "read_only_actual_runtime_receipts"
    assert result["jobs"] and result["jobs"][0]["job_id"] == "job_prior"
