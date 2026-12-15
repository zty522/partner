"""U3: CUA actions are shared across web/executor/bridge processes."""
from __future__ import annotations

import json
from pathlib import Path

from partner.cua.service import CuaService


def _workspace(tmp_path: Path) -> Path:
    cfg = tmp_path / "config"
    cfg.mkdir(parents=True)
    (cfg / "cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["fake"], "allowed_actions": ["screenshot", "type"],
        "approval_timeout_seconds": 30, "action_timeout_seconds": 5,
    }), encoding="utf-8")
    return tmp_path


def test_executor_request_visible_to_web_and_web_approval_visible_to_executor(tmp_path):
    ws = _workspace(tmp_path)
    executor = CuaService(ws)   # separate in-memory state, same state.json
    web = CuaService(ws)        # another process in production
    action = executor.request_action(call_id="call_1", app="fake", action="screenshot", params={},
                                     session_id="cua:msg_1")
    assert action["status"] == "pending_approval"
    # Web process sees the pending action created by the executor process.
    pending = web.list_approvals()
    assert [row["action_id"] for row in pending] == [action["action_id"]]
    web.approve(action["action_id"], True, decided_by="web", reason="test-approve")
    # Executor waiter reloads state and sees the web approval instead of timing out.
    assert executor.wait_for_approval(action["action_id"]) is True
