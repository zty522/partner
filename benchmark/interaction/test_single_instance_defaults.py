"""Single-instance collapse: defaults, compatibility reads, and web submit.

Local benchmark test (repo ``benchmark/`` is gitignored, like its siblings).
Covers the user-visible contract: no caller has to pick an instance anywhere.
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path("~/partner")

_OLLAMA_ENV = (
    "PARTNER_OLLAMA_BASE_URL", "PARTNER_OLLAMA_MODEL",
    "PARTNER_OLLAMA_TEXT_MODEL", "PARTNER_OLLAMA_EXECUTE_MODEL",
)


# --------------------------------------------------------------- web contract
def test_submit_endpoint_defaults_instance_to_01():
    from partner.web import api
    src = inspect.getsource(api.register_api_routes)
    assert 'body.get("instance") or "01"' in src
    # The three-way dispatch check is still mandatory.
    assert "project_id" in src and "direct_answer" in src


def _login_client(workspace_root):
    from partner.web.app import create_app
    from partner.web.auth import issue_token
    app = create_app(workspace_root=workspace_root)
    client = app.test_client()
    token = issue_token(subject_id="test-user", allowed_instances=["01"],
                        display_name="Tester")
    resp = client.post("/login", json={"token": token})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return client, resp.get_json()["csrf_token"]


def test_web_submit_without_instance_is_accepted(monkeypatch, tmp_path):
    """POST /api/submit with no "instance" key reaches the orchestrator as 01."""
    from partner.application import orchestrator

    class FakeResult:
        job_id = "job-single-1"
        assigned_instance = "01"
        persona_hint = "01"
        request_id = None
        fingerprint = "fp"
        owner_token = "tok"
        was_idempotent_hit = False
        status = "queued"

    captured: dict = {}

    def fake_orchestrate_submit(**kwargs):
        captured.update(kwargs)
        return FakeResult()

    monkeypatch.setattr(orchestrator, "orchestrate_submit", fake_orchestrate_submit)
    client, csrf = _login_client(str(tmp_path))
    resp = client.post("/api/submit",
                       json={"mode": "self_improvement", "message": "推进一次执行类任务"},
                       headers={"X-CSRF": csrf})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["assigned_instance"] == "01"
    assert body["job_id"] == "job-single-1"
    assert captured["persona_hint"] == "01"
    assert captured["mode"] == "self_improvement"


def test_web_submit_still_requires_one_dispatch_selector(tmp_path):
    client, csrf = _login_client(str(tmp_path))
    resp = client.post("/api/submit", json={"message": "hello"},
                       headers={"X-CSRF": csrf})
    assert resp.status_code == 400


# --------------------------------------------------------------- submit CLI
def test_resolve_instance_workspace_degrades_to_root(monkeypatch, tmp_path):
    monkeypatch.setenv("PARTNER_HOME", str(tmp_path))
    from partner.monitoring.instance_root import resolve_instance_workspace
    assert resolve_instance_workspace("01") == tmp_path
    legacy = tmp_path / "instances/01"
    legacy.mkdir(parents=True)
    assert resolve_instance_workspace("01") == legacy
