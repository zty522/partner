"""CUA turn cancel wiring: the planner's cancel signal is fed by real entry state.

The freefall planner accepts a cancel probe and checks it between streamed
chunks / command rounds.  These tests cover the production probe that
``cua_run`` builds from the safety kill switch and the durable job's
``cancel_requested`` flag, without starting a model, bridge or web server.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from partner.events import entry
from partner.events.entry import _cua_cancel_probe


class _FakeSafety:
    def __init__(self, stopped: bool = False):
        self.stopped = stopped
        self.calls: list[str] = []

    def check_kill(self, scope_id: str = ""):
        self.calls.append(scope_id)
        return {"stopped": self.stopped,
                "reason": "operator stop" if self.stopped else ""}


class _FakeJobs:
    def __init__(self, row=None):
        self.row = row
        self.lookups: list[str] = []

    def get(self, job_id: str):
        self.lookups.append(job_id)
        return self.row


def test_probe_reports_kill_switch_stop():
    safety = _FakeSafety(stopped=True)
    probe = _cua_cancel_probe("/tmp/ws", "job_1", safety=safety, job_scope="main",
                              min_interval=0.0)
    assert probe() is True
    assert safety.calls == ["main"]


def test_probe_reports_job_cancel_requested(monkeypatch):
    jobs = _FakeJobs({"job_id": "job_1", "cancel_requested": 1})
    monkeypatch.setattr("partner.index.job_repository.init", lambda workspace: jobs)
    safety = _FakeSafety(stopped=False)
    probe = _cua_cancel_probe("/tmp/ws", "job_1", safety=safety, min_interval=0.0)
    assert probe() is True
    assert jobs.lookups == ["job_1"]


def test_probe_is_false_when_nothing_requests_stop(monkeypatch):
    jobs = _FakeJobs({"job_id": "job_1", "cancel_requested": 0})
    monkeypatch.setattr("partner.index.job_repository.init", lambda workspace: jobs)
    probe = _cua_cancel_probe("/tmp/ws", "job_1", safety=_FakeSafety(False),
                              min_interval=0.0)
    assert probe() is False


def test_probe_tolerates_probe_errors(monkeypatch):
    class _BrokenSafety:
        def check_kill(self, scope_id: str = ""):
            raise RuntimeError("safety unavailable")

    def _broken_init(workspace):
        raise RuntimeError("job db unavailable")

    monkeypatch.setattr("partner.index.job_repository.init", _broken_init)
    probe = _cua_cancel_probe("/tmp/ws", "job_1", safety=_BrokenSafety(),
                              min_interval=0.0)
    assert probe() is False


def test_cua_run_supplies_a_cancel_probe(monkeypatch, tmp_path):
    """The unified entry must pass a callable cancel signal to the runner."""

    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config/cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["fake"], "engine": "freefall",
    }), encoding="utf-8")
    jobs = _FakeJobs({"job_id": "job_cancel", "cancel_requested": 1})
    monkeypatch.setattr("partner.index.job_repository.init", lambda workspace: jobs)
    captured: dict = {}

    def fake_run_cua_turn(**kwargs):
        captured.update(kwargs)
        return {"text": "已取消。", "status": "cancelled", "session_id": "web"}

    from partner.cua import chat_runner

    monkeypatch.setattr(chat_runner, "run_cua_turn", fake_run_cua_turn)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_cancel",
                          instance_id="01", event_id="evt_1")
    out = entry.cua_run(ctx, {
        "intent_contract": {"web_session_id": "web", "entry_provider": "p",
                            "entry_model": "m"},
        "request": "截图",
        "flow_outputs": {"understand": {"enabled": True, "auto_allowed_apps": [],
                                        "session_id": "sess", "allowlist_added": []}},
    })
    assert out["status"] == "failed"          # cancelled is never reported as success
    assert out["answer"] == "已取消。"
    probe = captured.get("cancel_event")
    assert callable(probe)
    assert probe() is True
    assert jobs.lookups
