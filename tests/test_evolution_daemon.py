"""G14: background evolution daemon: lease, quiet gate, checkpoint pause, resume."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.evolution.daemon import (DaemonBusy, EvolutionDaemon, user_activity)


def _job(workspace: Path, job_id: str, status: str) -> Path:
    path = workspace / "state" / "application" / "jobs" / f"{job_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"job_id": job_id, "status": status}), encoding="utf-8")
    return path


def _daemon(tmp_path: Path, runner=None, **kwargs) -> EvolutionDaemon:
    return EvolutionDaemon(tmp_path, quiet_seconds=0, runner=runner or (lambda ctx: {"ok": True, "summary": {"ran": True}}), **kwargs)


def test_single_owner_lease(tmp_path):
    first = _daemon(tmp_path)
    second = _daemon(tmp_path)
    first.acquire()
    with pytest.raises(DaemonBusy):
        second.acquire()
    busy = second.tick()
    assert busy["executed"] is False and busy["status"] == "busy"
    first.release()
    second.acquire()
    second.release()


def test_user_job_blocks_cycle_then_runs_after_it_ends(tmp_path):
    calls = []

    def runner(ctx):
        calls.append(ctx["cycle"])
        return {"ok": True, "summary": {"cycle": ctx["cycle"]}}

    daemon = _daemon(tmp_path, runner=runner)
    job = _job(tmp_path, "job_user", "running")
    assert user_activity(tmp_path, quiet_seconds=0)["reason"] == "user_job_active"
    gated = daemon.tick()
    assert gated["executed"] is False and gated["status"] == "waiting_user"
    assert calls == []
    job.write_text(json.dumps({"job_id": "job_user", "status": "completed"}), encoding="utf-8")
    ran = daemon.tick()
    assert ran["executed"] is True and ran["status"] == "completed" and calls == [1]
    daemon.release()


def test_new_user_activity_checkpoints_then_auto_resumes(tmp_path):
    state = {"calls": 0}

    def runner(ctx):
        state["calls"] += 1
        if state["calls"] == 1:
            _job(tmp_path, "job_new_activity", "running")
        return {"ok": True, "summary": {"calls": state["calls"]}}

    daemon = _daemon(tmp_path, runner=runner)
    paused = daemon.tick()
    assert paused["executed"] is True and paused["status"] == "paused"
    stored = daemon.state()
    assert stored["status"] == "paused" and stored["pause_reason"] == "user_activity"
    assert stored["checkpoint"]["phase"] == "after_cycle"
    blocked = daemon.tick()
    assert blocked["executed"] is False and blocked["status"] == "paused"
    _job(tmp_path, "job_new_activity", "completed")
    resumed = daemon.tick()
    assert resumed["executed"] is True and resumed["status"] == "completed"
    events = (tmp_path / "state/evolution/daemon_events.jsonl").read_text(encoding="utf-8")
    assert "checkpoint_paused" in events and "resumed_after_quiet" in events
    daemon.release()


def test_restart_recovers_checkpoint_and_stale_lease(tmp_path):
    calls = []
    first = _daemon(tmp_path, runner=lambda ctx: calls.append(1) or {"ok": True})
    first.acquire()
    first._save_state(status="running", checkpoint={"phase": "cycle", "cycle": 1})
    lease = json.loads(first.lease_path.read_text(encoding="utf-8"))
    lease["expires_at"] = 0
    first.lease_path.write_text(json.dumps(lease), encoding="utf-8")
    second = _daemon(tmp_path, runner=lambda ctx: calls.append(2) or {"ok": True})
    result = second.tick()
    assert result["executed"] is True and calls == [2]
    events = (tmp_path / "state/evolution/daemon_events.jsonl").read_text(encoding="utf-8")
    assert '"event": "recovered"' in events
    second.release()


def test_budget_pause_and_resume(tmp_path):
    daemon = _daemon(tmp_path, max_cycles_per_day=1)
    assert daemon.tick()["status"] == "completed"
    assert daemon.tick()["status"] == "budget_exhausted"
    daemon.resume()
    assert daemon.state()["status"] == "idle"
    daemon.pause("manual")
    assert daemon.tick()["status"] == "paused"
    daemon.release()


def test_default_cycle_refreshes_usage_backlog(tmp_path):
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "conv_x.json").write_text(json.dumps({
        "conversation_id": "conv_x",
        "messages": [{"role": "user", "text": "不对，应该是另一个答案"}]}), encoding="utf-8")
    daemon = _daemon(tmp_path)
    daemon.runner = None
    result = daemon.tick()
    assert result["executed"] is True
    assert (tmp_path / "state/usage/backlog.json").is_file()
    daemon.release()
