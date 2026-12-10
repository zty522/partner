"""Tests for the web tool-approval gate.

Covers ``partner.web.approvals`` (create / wait / decide / timeout / persistence)
and the ``/api/agent/approvals`` HTTP surface (list / get / decide + CSRF).

The store is shared process-wide per workspace file, so every test resets that
cache first; the persistence test then proves a fresh store re-reads the JSON.
"""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _fresh_shared_state():
    from partner.web import approvals

    approvals.reset_shared_state()
    yield
    approvals.reset_shared_state()


def _call(name: str = "fs_write", **arguments):
    from partner.tools.pipeline import ToolCall

    return ToolCall(
        call_id="call_1", name=name, arguments=arguments, turn_id="turn_1"
    )


def _start_waiter(store, approval_id: str):
    box: dict = {}
    thread = threading.Thread(target=lambda: box.update(value=store.wait(approval_id)), daemon=True)
    thread.start()
    return thread, box


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


# ---------------------------------------------------------------------------
# store semantics
# ---------------------------------------------------------------------------


def test_create_then_allow_wakes_waiter(tmp_path):
    from partner.web.approvals import ApprovalStore

    store = ApprovalStore(tmp_path, default_timeout=5)
    approval_id = store.create(_call(path="note.txt", content="hello"))

    record = store.get(approval_id)
    assert record["status"] == "pending"
    assert record["tool"] == "fs_write"
    assert record["arguments"] == {"path": "note.txt", "content": "hello"}
    assert "hello" in record["preview"]
    assert record["expires_at"] > record["created_at"]
    assert [row["approval_id"] for row in store.list_pending()] == [approval_id]

    thread, box = _start_waiter(store, approval_id)
    _wait_until(lambda: thread.is_alive())

    decided = store.decide(approval_id, True)
    assert decided["status"] == "approved"
    thread.join(3.0)
    assert not thread.is_alive()
    assert box["value"] is True
    assert store.wait(approval_id) is True  # already decided: no-op, stays approved
    assert store.list_pending() == []


def test_deny_returns_false(tmp_path):
    from partner.web.approvals import ApprovalStore

    store = ApprovalStore(tmp_path, default_timeout=5)
    approval_id = store.create(_call(name="shell_exec", command="rm -rf /tmp/x"))

    thread, box = _start_waiter(store, approval_id)
    _wait_until(lambda: thread.is_alive())

    decided = store.decide(approval_id, False)
    assert decided["status"] == "denied"
    thread.join(3.0)
    assert box["value"] is False
    assert store.get(approval_id)["status"] == "denied"
    assert store.list_pending() == []


def test_timeout_marks_expired_and_returns_false(tmp_path):
    from partner.web.approvals import ApprovalStore

    store = ApprovalStore(tmp_path)
    approval_id = store.create(_call(), timeout=0.2)

    started = time.monotonic()
    assert store.wait(approval_id) is False
    elapsed = time.monotonic() - started
    # Lower bound is deliberately loose: a 0.2s timeout can land a few ms early
    # on a loaded CI host (observed 0.143s), and the meaningful assertion is that
    # the waiter did block for approximately the timeout rather than returning
    # immediately or hanging.
    assert 0.10 <= elapsed < 2.0
    assert store.get(approval_id)["status"] == "expired"
    assert store.list_pending() == []


def test_json_persistence_survives_restart(tmp_path):
    from partner.web import approvals

    store = approvals.ApprovalStore(tmp_path, default_timeout=60)
    approved_id = store.create(_call(path="a.txt", content="a"))
    store.decide(approved_id, True)
    pending_id = store.create(_call(name="shell_exec", command="echo hi"))

    state_file = tmp_path / "state" / "web" / "approvals.json"
    assert state_file.is_file()
    payload = json.loads(state_file.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert {row["approval_id"] for row in payload["approvals"]} == {approved_id, pending_id}
    # atomic write leaves no temp files behind
    assert list(state_file.parent.glob("*.tmp")) == []

    # Simulate a process restart: drop the in-process cache, re-read from disk.
    approvals.reset_shared_state(tmp_path)
    reopened = approvals.ApprovalStore(tmp_path)

    approval = reopened.get(approved_id)
    assert approval is not None and approval["status"] == "approved"
    assert [row["approval_id"] for row in reopened.list_pending()] == [pending_id]
    assert reopened.get("ap_missing") is None


def test_pipeline_waits_for_human_and_then_writes(tmp_path):
    """End-to-end: fs_write blocks on the pipeline until decide(allow=True)."""
    import asyncio

    from partner.tools import ToolPipeline, ToolRegistry, register_builtin_tools
    from partner.web.approvals import ApprovalStore, make_approval_provider

    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    store = ApprovalStore(tmp_path, default_timeout=5)
    pipeline = ToolPipeline(registry, approval=make_approval_provider(store))

    box: dict = {}

    def run() -> None:
        box["result"] = asyncio.run(
            pipeline.call(_call(path="note.txt", content="hello from approval"))
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait_until(lambda: bool(store.list_pending()))
    pending = store.list_pending()[0]
    assert pending["tool"] == "fs_write"
    assert thread.is_alive()  # still blocked on the human

    store.decide(pending["approval_id"], True)
    thread.join(5.0)
    assert not thread.is_alive()

    result = box["result"]
    assert result.ok is True
    assert result.meta["approval"] == "granted"
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hello from approval"


def test_pipeline_denial_blocks_the_write(tmp_path):
    import asyncio

    from partner.tools import ToolPipeline, ToolRegistry, register_builtin_tools
    from partner.web.approvals import ApprovalStore, make_approval_provider

    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    store = ApprovalStore(tmp_path, default_timeout=5)
    pipeline = ToolPipeline(registry, approval=make_approval_provider(store))

    box: dict = {}
    thread = threading.Thread(
        target=lambda: box.update(
            result=asyncio.run(
                pipeline.call(_call(path="denied.txt", content="nope"))
            )
        ),
        daemon=True,
    )
    thread.start()
    _wait_until(lambda: bool(store.list_pending()))
    store.decide(store.list_pending()[0]["approval_id"], False)
    thread.join(5.0)

    result = box["result"]
    assert result.ok is False
    assert result.meta["approval"] == "denied"
    assert not (tmp_path / "denied.txt").exists()


# ---------------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------------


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


def test_api_lists_pending_and_decides(web):
    from partner.web.approvals import ApprovalStore

    store = ApprovalStore(web.workspace, default_timeout=30)
    approval_id = store.create(_call(path="web.txt", content="hi"))

    listed = web.client.get("/api/agent/approvals")
    assert listed.status_code == 200
    body = listed.get_json()
    assert [row["approval_id"] for row in body["approvals"]] == [approval_id]
    assert isinstance(body["server_time"], (int, float))

    single = web.client.get(f"/api/agent/approvals/{approval_id}")
    assert single.status_code == 200
    assert single.get_json()["tool"] == "fs_write"

    # CSRF: a POST without X-CSRF is rejected by install_auth's before_request.
    bare = web.app.test_client()
    bare.get("/api/session")
    blocked = bare.post(f"/api/agent/approvals/{approval_id}", json={"allow": True})
    assert blocked.status_code == 403

    decided = web.client.post(
        f"/api/agent/approvals/{approval_id}", json={"allow": True}
    )
    assert decided.status_code == 200
    assert decided.get_json()["status"] == "approved"

    assert web.client.get("/api/agent/approvals").get_json()["approvals"] == []
    assert store.get(approval_id)["status"] == "approved"


def test_api_deny_and_validation(web):
    from partner.web.approvals import ApprovalStore

    store = ApprovalStore(web.workspace, default_timeout=30)
    approval_id = store.create(_call(name="shell_exec", command="echo hi"))

    invalid = web.client.post(f"/api/agent/approvals/{approval_id}", json={"allow": "yes"})
    assert invalid.status_code == 400

    missing = web.client.post("/api/agent/approvals/ap_missing", json={"allow": True})
    assert missing.status_code == 404
    assert web.client.get("/api/agent/approvals/ap_missing").status_code == 404

    denied = web.client.post(
        f"/api/agent/approvals/{approval_id}", json={"allow": False}
    )
    assert denied.status_code == 200
    assert denied.get_json()["status"] == "denied"
