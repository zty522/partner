"""HTTP API tests for `/api/eval/*` (Flask test client, temp workspace)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


def _probe_suite(suite_id: str, version: int, *, failing: bool) -> dict:
    fixture = "tool_policy_violation.json" if failing else "tool_policy_read_only.json"
    return {
        "suite_id": suite_id,
        "suite_version": version,
        "title": f"Probe {suite_id} v{version}",
        "description": "api probe",
        "tags": ["probe"],
        "config": {"judge": {"enabled": False}},
        "gate": {"min_pass_rate": 1.0, "max_failures": 0, "required_checks": ["tool_policy.probe"]},
        "checks": [{
            "check_id": "tool_policy.probe",
            "impl": "tool_policy",
            "kind": "deterministic",
            "description": "Read-only profile tool policy probe.",
            "severity": "critical",
            "weight": 1.0,
            "params": {"fixture": fixture, "profile": "read_only"},
        }],
    }


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app
    from partner.web.eval_api import register_eval_routes

    app = create_app(workspace_root=str(tmp_path))
    if "eval_suites" not in app.view_functions:  # root may already wire the routes
        register_eval_routes(app)
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def test_suites_run_report_replay_compare_gate_evidence(web):
    suites = web.client.get("/api/eval/suites").get_json()
    keys = {(row["suite_id"], row["suite_version"]) for row in suites["suites"]}
    assert {("agent_contract", 1), ("agent_contract", 2), ("data_safety", 1)} <= keys

    detail = web.client.get("/api/eval/suites/agent_contract").get_json()
    assert detail["versions"] == [1, 2]
    assert detail["suite"]["check_count"] == 7
    assert detail["suite"]["origin"] == "builtin"
    assert web.client.get("/api/eval/suites/nope").status_code == 404

    # Run v1 and v2 through the API (persisted).
    r1 = web.client.post("/api/eval/runs", json={"suite_id": "agent_contract", "version": 1})
    assert r1.status_code == 201
    run1 = r1.get_json()["run"]
    assert run1["summary"]["ok"] is True
    assert run1["summary"]["total"] == 6
    assert run1["cost"]["model_calls"] == 0
    assert run1["cost"]["cost_usd"] == 0.0
    r2 = web.client.post("/api/eval/runs", json={"suite_id": "agent_contract", "version": 2})
    assert r2.status_code == 201
    run2 = r2.get_json()["run"]

    runs = web.client.get("/api/eval/runs").get_json()
    assert runs["count"] == 2
    assert {row["run_id"] for row in runs["runs"]} == {run1["run_id"], run2["run_id"]}
    got = web.client.get(f"/api/eval/runs/{run1['run_id']}").get_json()
    assert got["checks_digest"] == run1["checks_digest"]
    assert web.client.get("/api/eval/runs/run_missing").status_code == 404

    report_md = web.client.get(f"/api/eval/runs/{run1['run_id']}/report?format=md")
    assert report_md.status_code == 200
    assert report_md.mimetype.startswith("text/markdown")
    text = report_md.get_data(as_text=True)
    assert run1["run_id"] in text and "tool_policy.read_only_denies_write" in text
    report_json = web.client.get(f"/api/eval/runs/{run1['run_id']}/report?format=json").get_json()
    assert report_json["run"]["run_id"] == run1["run_id"]
    assert web.client.get(f"/api/eval/runs/{run1['run_id']}/report?format=xml").status_code == 400

    replay = web.client.post(f"/api/eval/runs/{run1['run_id']}/replay")
    assert replay.status_code == 200
    assert replay.get_json()["matched"] is True
    assert replay.get_json()["differences"] == []

    compared = web.client.post("/api/eval/compare", json={
        "base_run_id": run1["run_id"], "candidate_run_id": run2["run_id"],
    })
    assert compared.status_code == 200
    cmp_body = compared.get_json()
    assert cmp_body["comparison"]["verdict"] == "improved"
    assert cmp_body["comparison"]["regressions"] == []
    assert cmp_body["comparison"]["suite_diff"]["checks_added"] == [
        "tool_policy.workspace_write_allows_write_denies_shell"
    ]
    assert web.client.post("/api/eval/compare", json={"base_run_id": run1["run_id"]}).status_code == 400
    assert web.client.post("/api/eval/compare", json={
        "base_run_id": "run_missing", "candidate_run_id": run2["run_id"],
    }).status_code == 404

    gate = web.client.post("/api/eval/gate", json={"run_id": run2["run_id"]})
    assert gate.status_code == 200
    gate_body = gate.get_json()
    assert gate_body["decision"]["verdict"] == "pass"
    assert gate_body["decision"]["exit_code"] == 0
    assert gate_body["evidence"]["gate_adapter"]["rules_inlined"] is False
    assert gate_body["evidence"]["gate_adapter"]["available"] is False
    assert gate_body["evidence_paths"]["json"]

    evidence_list = web.client.get("/api/eval/evidence").get_json()
    assert evidence_list["count"] == 1
    evidence_id = evidence_list["evidence"][0]["evidence_id"]
    evidence = web.client.get(f"/api/eval/evidence/{evidence_id}").get_json()
    assert evidence["gate"]["verdict"] == "pass"
    assert web.client.get("/api/eval/evidence/ev_missing").status_code == 404
    assert web.client.get("/api/eval/evidence/..%2Fescape").status_code in {400, 404}

    # run-and-gate in one call.
    combined = web.client.post("/api/eval/run-and-gate", json={"suite_id": "data_safety", "version": 1})
    assert combined.status_code == 200
    combined_body = combined.get_json()
    assert combined_body["decision"]["verdict"] == "pass"
    assert combined_body["run"]["suite_id"] == "data_safety"

    # Defaults to latest version when version is omitted.
    latest = web.client.post("/api/eval/runs", json={"suite_id": "agent_contract"})
    assert latest.status_code == 201
    assert latest.get_json()["run"]["suite_version"] == 2


def test_registering_failing_probe_suite_produces_gate_fail(web):
    created = web.client.post("/api/eval/suites", json={"suite": _probe_suite("api_probe", 1, failing=False)})
    assert created.status_code == 201
    assert created.get_json()["registered"] is True
    again = web.client.post("/api/eval/suites", json={"suite": _probe_suite("api_probe", 1, failing=False)})
    assert again.status_code == 200
    assert again.get_json()["registered"] is False
    # Same id/version with different content is rejected.
    mutated = web.client.post("/api/eval/suites", json={"suite": _probe_suite("api_probe", 1, failing=True)})
    assert mutated.status_code == 400
    assert web.client.post("/api/eval/suites", json={"suite": {"suite_id": "x"}}).status_code == 400
    assert web.client.post("/api/eval/suites", json={}).status_code == 400

    # v1 passes, v2 (failing fixture) regresses and the gate rejects it (422).
    web.client.post("/api/eval/suites", json={"suite": _probe_suite("api_probe", 2, failing=True)})
    base = web.client.post("/api/eval/runs", json={"suite_id": "api_probe", "version": 1}).get_json()["run"]
    cand = web.client.post("/api/eval/runs", json={"suite_id": "api_probe", "version": 2}).get_json()["run"]
    assert base["summary"]["ok"] is True
    assert cand["summary"]["ok"] is False

    compared = web.client.post("/api/eval/compare", json={
        "base_run_id": base["run_id"], "candidate_run_id": cand["run_id"],
    }).get_json()["comparison"]
    assert compared["verdict"] == "regression"
    assert compared["regressions"][0]["kind"] == "pass_to_fail"

    gated = web.client.post("/api/eval/gate", json={
        "run_id": cand["run_id"], "base_run_id": base["run_id"],
    })
    assert gated.status_code == 422
    body = gated.get_json()
    assert body["decision"]["verdict"] == "fail"
    assert body["decision"]["exit_code"] == 1
    assert body["decision"]["regressions"] == 1
    assert body["evidence"]["comparison"]["verdict"] == "regression"

    # Threshold overrides via API.
    over = web.client.post("/api/eval/gate", json={
        "run_id": base["run_id"], "thresholds": {"max_duration_ms": 0.000001},
    })
    assert over.status_code == 422
    assert any(req["name"] == "max_duration_ms" and not req["ok"]
               for req in over.get_json()["decision"]["requirements"])
    assert web.client.post("/api/eval/gate", json={"thresholds": "bad"}).status_code == 400


def test_auth_and_csrf_enforced(web, monkeypatch):
    client = web.app.test_client()
    client.environ_base.pop("HTTP_X_CSRF", None)
    assert client.get("/api/session").status_code == 200
    assert client.post("/api/eval/runs", json={"suite_id": "agent_contract"}).status_code == 403
    assert client.post("/api/eval/gate", json={"run_id": "x"}).status_code == 403

    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "0")
    from partner.web.app import create_app
    from partner.web.eval_api import register_eval_routes

    app = create_app(workspace_root=str(web.workspace))
    if "eval_suites" not in app.view_functions:
        register_eval_routes(app)
    app.config["TESTING"] = True
    anon = app.test_client()
    assert anon.get("/api/eval/suites").status_code == 401
    assert anon.get("/api/eval/runs").status_code == 401
    # Without a session there is no CSRF token, so non-GET is rejected at the
    # global CSRF gate (403) before the route-level 401 check.
    assert anon.post("/api/eval/compare", json={}).status_code == 403
