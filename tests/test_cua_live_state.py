from __future__ import annotations

import base64
import json

import pytest

from partner.cua.live_state import LiveState


def test_live_state_bounds_actions_rounds_and_projects_fields():
    state = LiveState(max_actions=2, max_rounds=1)
    state.update_run(session_id="s1", model="gpt-test", engine="freefall", mode="drive", status="running")
    state.record_action({"action_id": "a1", "app": "desktop", "action": "click", "status": "completed", "elapsed_ms": 12})
    state.record_action({"action_id": "a2", "app": "desktop", "action": "type", "status": "completed"})
    state.record_action({"action_id": "a3", "app": "desktop", "action": "screenshot", "status": "completed"})
    state.record_planner_round(1, command="click 1 2", elapsed_ms=8)
    state.record_planner_round(2, command="done", elapsed_ms=3)
    snapshot = state.snapshot()
    assert snapshot["session_id"] == "s1"
    assert [row["action_id"] for row in snapshot["actions"]] == ["a2", "a3"]
    assert [row["round"] for row in snapshot["planner_rounds"]] == [2]
    assert snapshot["recent_actions"] == snapshot["actions"]


def test_live_state_frame_and_sse_are_bounded_and_serializable():
    state = LiveState()
    raw = b"\xff\xd8fake-jpeg"
    frame = state.record_frame(raw, source="fake-bridge")
    assert frame["source"] == "fake-bridge"
    assert base64.b64decode(frame["data_url"].split(",", 1)[1]) == raw
    payload = state.sse_event()
    assert payload.startswith("event: state\ndata: ")
    data = json.loads(payload.split("\n", 1)[1][6:])
    assert data["frame"]["bytes"] == len(raw)


def test_live_state_rejects_invalid_frames():
    state = LiveState()
    with pytest.raises(ValueError):
        state.record_frame(b"not-an-image")
    with pytest.raises(ValueError):
        state.record_frame("not-base64")
