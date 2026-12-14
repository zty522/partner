"""G15: evolution console projection, actions, SSE and approval flow."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from partner.usage.backlog import CandidateBacklog


@pytest.fixture()
def console(tmp_path, monkeypatch):
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["subject"] = {"subject_id": "tester", "display_name": "Tester"}
        sess["csrf_token"] = "csrf-test"
    return client, tmp_path


def _seed(tmp_path: Path) -> None:
    evo = tmp_path / "state" / "evolution"
    evo.mkdir(parents=True)
    (evo / "daemon_state.json").write_text(json.dumps({
        "status": "idle", "owner_id": "d1", "cycles_completed": 2,
        "cycles_today": 1, "last_cycle_at": "2026-12-10T10:00:00+00:00",
        "checkpoint": {"phase": "completed", "cycle": 2}}), encoding="utf-8")
    (evo / "daemon_events.jsonl").write_text(
        json.dumps({"at": "2026-12-10T10:00:00+00:00", "event": "cycle_started", "cycle": 1})
        + "\n" + json.dumps({"at": "2026-12-10T10:00:01+00:00", "event": "cycle_completed", "cycle": 1})
        + "\n", encoding="utf-8")
    (evo / "instructions.jsonl").write_text(
        json.dumps({"at": "2026-12-10T10:00:00+00:00", "instruction": "focus on tests"}) + "\n",
        encoding="utf-8")
    applied = evo / "applied" / "cand_1"
    applied.mkdir(parents=True)
    (applied / "apply.json").write_text(json.dumps({
        "candidate_id": "cand_1", "applied": True, "rolled_back": False,
        "production_effective": True, "reason": "ok",
        "benchmark": {"candidate": {"ok": True}},
        "business": {"kind": "benchmark", "status": "completed"}}), encoding="utf-8")
    CandidateBacklog(tmp_path).refresh([
        {"type": "correction", "severity": 4, "evidence": "fix it", "conversation_id": "c1"}])


def _h():
    return {"X-CSRF": "csrf-test"}


def test_snapshot_and_timeline(console):
    client, tmp_path = console
    _seed(tmp_path)
    value = client.get("/api/evolution")
    assert value.status_code == 200
    data = value.get_json()
    assert data["daemon"]["status"] == "idle"
    assert data["daemon"]["cycles_completed"] == 2
    assert any(event["event"] == "cycle_completed" for event in data["timeline"])
    assert data["candidates"][0]["candidate_id"] == "usage_correction"
    assert data["applied"][0]["production_effective"] is True
    assert data["instructions"][0]["instruction"] == "focus on tests"
    timeline = client.get("/api/evolution/events?since_seq=1&limit=5").get_json()
    assert timeline["count"] == 1 and timeline["events"][0]["event"] == "cycle_completed"


def test_actions_pause_resume_instruct_and_approve(console):
    client, tmp_path = console
    _seed(tmp_path)
    paused = client.post("/api/evolution/actions", json={"action": "pause", "reason": "manual"},
                         headers=_h())
    assert paused.status_code == 200 and paused.get_json()["daemon"]["status"] == "paused"
    assert client.get("/api/evolution").get_json()["daemon"]["status"] == "paused"
    resumed = client.post("/api/evolution/actions", json={"action": "resume"}, headers=_h())
    assert resumed.get_json()["daemon"]["status"] == "idle"
    instructed = client.post("/api/evolution/actions",
                             json={"action": "instruct", "text": "run benchmark next"}, headers=_h())
    assert instructed.status_code == 200
    approved = client.post("/api/evolution/actions",
                           json={"action": "approve", "kind": "backlog",
                                 "target": "usage_correction", "notes": "looks right"},
                           headers=_h())
    assert approved.status_code == 200
    candidate = client.get("/api/evolution").get_json()["candidates"][0]
    assert candidate["status"] == "accepted"
    assert any(row["instruction"] == "run benchmark next"
               for row in client.get("/api/evolution").get_json()["instructions"])


def test_run_now_and_sse_and_auth(console):
    client, tmp_path = console
    _seed(tmp_path)
    stream = client.get("/api/evolution/events/stream", headers=_h())
    assert stream.status_code == 200 and stream.mimetype == "text/event-stream"
    assert "event: end" in stream.get_data(as_text=True)
    run = client.post("/api/evolution/actions", json={"action": "run_now"}, headers=_h())
    assert run.status_code == 200 and run.get_json()["accepted"] is True
    deadline = time.time() + 5
    while time.time() < deadline:
        state = json.loads((tmp_path / "state/evolution/daemon_state.json").read_text(encoding="utf-8"))
        if int(state.get("cycles_completed") or 0) > 2:
            break
        time.sleep(0.05)
    anonymous = client.application.test_client()
    assert anonymous.get("/api/evolution").status_code == 401


def test_invalid_action_is_rejected(console):
    client, tmp_path = console
    _seed(tmp_path)
    value = client.post("/api/evolution/actions", json={"action": "nope"}, headers=_h())
    assert value.status_code == 400
    missing = client.post("/api/evolution/actions", json={"action": "instruct"}, headers=_h())
    assert missing.status_code == 400


def test_replay_evidence_is_visible_in_console_history(console):
    client, tmp_path = console
    _seed(tmp_path)
    replay_dir = tmp_path / "state" / "evolution" / "replays"
    replay_dir.mkdir(parents=True)
    (replay_dir / "replay_code_copy.json").write_text(json.dumps({
        "replay_id": "replay_code_copy", "created_at": "2026-12-14T14:00:00+00:00",
        "request": "回放：代码块复制功能的行为验收", "decision": "promoted",
        "summary": "baseline 0/3 → candidate 3/3", "production_effective": False,
        "report_path": "/tmp/replay.json"}), encoding="utf-8")
    data = client.get("/api/evolution").get_json()
    rows = [row for row in data["self_evolution"]["history"] if row.get("source") == "replay"]
    assert len(rows) == 1
    assert rows[0]["outcome"] == "回放通过"
    assert "baseline" in rows[0]["summary"]
