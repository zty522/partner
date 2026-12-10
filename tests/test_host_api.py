"""G10: local Host API/SDK (token auth, submit/status/events/SSE, SDK client)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

TOKEN = "host_test_token_123"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_HOST_TOKEN", TOKEN)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    return app.test_client(), tmp_path


def _h(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


def test_health_public_and_capabilities_require_token(client):
    api, _ws = client
    health = api.get("/api/host/health")
    assert health.status_code == 200 and health.get_json()["ok"] is True
    assert api.get("/api/host/capabilities").status_code == 401
    bad = api.get("/api/host/capabilities", headers=_h("wrong"))
    assert bad.status_code == 401
    caps = api.get("/api/host/capabilities", headers=_h())
    assert caps.status_code == 200
    body = caps.get_json()
    assert body["api_version"] == 1
    assert "submit" in body["endpoints"]


def test_submit_status_and_validation(client):
    api, ws = client
    bad = api.post("/api/host/jobs", json={}, headers=_h())
    assert bad.status_code == 400
    assert api.post("/api/host/jobs", json={"message": "x", "mode": "nope"},
                    headers=_h()).status_code == 400
    submitted = api.post("/api/host/jobs",
                         json={"message": "用一句话总结当前项目状态", "client": "test"},
                         headers=_h())
    assert submitted.status_code == 202
    job_id = submitted.get_json()["job_id"]
    assert job_id.startswith("job_")
    status = api.get(f"/api/host/jobs/{job_id}", headers=_h())
    assert status.status_code == 200
    assert status.get_json()["job_id"] == job_id
    assert status.get_json()["status"]
    assert api.get("/api/host/jobs/job_missing", headers=_h()).status_code == 404


def test_events_json_and_sse_replay(client):
    api, ws = client
    job_id = "job_events_fixture"
    (ws / "state/application/jobs").mkdir(parents=True, exist_ok=True)
    (ws / "state/application/jobs" / f"{job_id}.json").write_text(
        json.dumps({"status": "completed", "flow_type": "project_iteration"}),
        encoding="utf-8")
    log_dir = ws / "state/run_logs" / job_id
    log_dir.mkdir(parents=True)
    rows = [
        {"seq": 1, "at": "2026-12-10T10:00:00", "event_type": "run_intake", "status": "ok"},
        {"seq": 2, "at": "2026-12-10T10:00:01", "event_type": "flow_plan", "status": "ok"},
        {"seq": 3, "at": "2026-12-10T10:00:02", "event_type": "job_terminal", "status": "completed"},
    ]
    (log_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    value = api.get(f"/api/host/jobs/{job_id}/events?since_seq=1&limit=10", headers=_h())
    assert value.status_code == 200
    body = value.get_json()
    assert [row["seq"] for row in body["events"]] == [2, 3]
    assert body["next_since_seq"] == 3
    stream = api.get(f"/api/host/jobs/{job_id}/events/stream", headers=_h())
    assert stream.status_code == 200
    assert stream.mimetype == "text/event-stream"
    text = stream.get_data(as_text=True)
    assert "id: 1" in text and "event: end" in text


def test_token_file_fallback_and_missing_token(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_HOST_TOKEN", raising=False)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    api = app.test_client()
    assert api.get("/api/host/capabilities").status_code == 503
    from partner.web.host_api import ensure_host_token, token_path

    token = ensure_host_token(tmp_path)
    assert token_path(tmp_path).is_file()
    assert api.get("/api/host/capabilities",
                   headers={"X-Host-Token": token}).status_code == 200


def test_sdk_client_uses_transport_and_paths():
    from partner.web.host_api import PartnerHostClient

    calls = []

    def transport(method, path, payload):
        calls.append((method, path, payload))
        if path.endswith("/health"):
            return 200, {"ok": True}
        if path == "/api/host/jobs":
            return 202, {"ok": True, "job_id": "job_sdk"}
        if path.startswith("/api/host/jobs/job_sdk/events"):
            return 200, {"ok": True, "events": []}
        return 200, {"ok": True, "job_id": "job_sdk", "status": "completed"}

    sdk = PartnerHostClient(token=TOKEN, transport=transport)
    assert sdk.health()["ok"] is True
    assert sdk.submit_job("hello")["job_id"] == "job_sdk"
    assert sdk.job("job_sdk")["status"] == "completed"
    assert sdk.events("job_sdk", since_seq=2)["ok"] is True
    assert sdk.wait("job_sdk", timeout=1, interval=0.01)["status"] == "completed"
    assert calls[0] == ("GET", "/api/host/health", None)
    assert calls[1][0] == "POST" and calls[1][2]["message"] == "hello"
