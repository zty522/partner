"""HTTP route tests for ``partner.web.subagent_api`` (``/api/subagents/*``).

The app is built by the real factory and the additive route module is
registered explicitly (``partner/web/app.py`` is wired by the root agent).
Auth/CSRF come from the existing ``install_auth`` hook; a fake manager runner
keeps the tests LLM-free.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from partner.subagents import SubagentManager, reset_live_owners
from test_subagents_support import FakeRunner, wait_until


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app
    from partner.web.subagent_api import (
        install_subagent_manager,
        reset_subagent_api_state,
    )

    app = create_app(workspace_root=str(tmp_path))
    # routes are registered by partner/web/app.py (root integration); do not double-register
    app.config["TESTING"] = True
    runner = FakeRunner()
    manager = SubagentManager(tmp_path, runner=runner, max_active=8)
    install_subagent_manager(tmp_path, manager)
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200, session.data
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    env = SimpleNamespace(
        app=app, client=client, workspace=tmp_path, manager=manager, runner=runner,
        reset=reset_subagent_api_state,
    )
    yield env
    # stop the injected manager first, then the process-wide cache
    runner.release_all()
    manager.shutdown(stop_workers=True)
    reset_subagent_api_state(tmp_path)
    reset_live_owners(tmp_path)


def _spawn(web, **payload):
    body = {"prompt": "调研工作区", "title": "调研", "parent_session_id": "sess_parent",
            "parent_agent": "lead"}
    body.update(payload)
    response = web.client.post("/api/subagents", json=body)
    return response


def _spawn_running(web, **payload):
    response = _spawn(web, **payload)
    assert response.status_code == 201, response.get_json()
    view = response.get_json()["subagent"]
    web.runner.wait_started(view["name"])
    wait_until(lambda: web.manager.store.get_subagent(view["name"])["status"] == "running")
    return view


def _finish(web, name):
    web.runner.release_agent(name)
    wait_until(lambda: web.manager.store.get_subagent(name)["status"] == "waiting_parent_approval")
    approvals = web.client.get("/api/subagents/approvals").get_json()["approvals"]
    return next(row for row in approvals if row["agent_name"] == name)


# ---------------------------------------------------------------------------
# CSRF + spawn/list/get
# ---------------------------------------------------------------------------


def test_spawn_is_csrf_protected_async_and_listed(web):
    bare = web.app.test_client()
    bare.get("/api/session")
    blocked = bare.post("/api/subagents", json={"prompt": "x"})
    assert blocked.status_code == 403

    started_list = web.client.get("/api/subagents").get_json()
    assert started_list["subagents"] == []
    assert started_list["capacity"]["max_active"] == 8

    response = _spawn(web, title="研究 A", name="research-a")
    assert response.status_code == 201
    body = response.get_json()
    view = body["subagent"]
    assert view["name"] == "parent/research-a"
    assert view["parent"] == "parent"
    assert view["parent_session_id"] == "sess_parent"
    assert view["parent_agent"] == "lead"
    assert view["status"] in {"queued", "running"}
    assert view["child_session_id"].startswith("sess_")
    assert view["elapsed_seconds"] >= 0.0
    assert view["requires_human"] is False
    assert view["approval_id"] == ""
    assert "server_time" in body

    name = view["name"]
    web.runner.wait_started(name)
    wait_until(lambda: web.manager.store.get_subagent(name)["status"] == "running")

    listed = web.client.get("/api/subagents").get_json()
    assert [row["name"] for row in listed["subagents"]] == [name]
    assert listed["subagents"][0]["status"] == "running"
    assert listed["parents"][0]["working"] is True
    assert listed["capacity"]["active"] == 1
    assert listed["approvals"] == []

    detail = web.client.get(f"/api/subagents/{name}")
    assert detail.status_code == 200
    payload = detail.get_json()
    assert payload["subagent"]["name"] == name
    assert payload["messages"] == []
    assert [row["action"] for row in payload["audit"]] == ["spawn", "start"]

    by_id = web.client.get(f"/api/subagents/{view['id']}")
    assert by_id.status_code == 200 and by_id.get_json()["subagent"]["name"] == name

    result = web.client.get(f"/api/subagents/{name}/result").get_json()
    assert result["accepted"] is False and result["status"] == "running"

    # Explicit wait times out cleanly (never blocks by default).
    waited = web.client.post(f"/api/subagents/{name}/wait", json={"timeout_seconds": 0.05})
    assert waited.status_code == 200
    assert waited.get_json()["timed_out"] is True
    assert waited.get_json()["status"] == "running"

    approval = _finish(web, name)
    waited = web.client.post(f"/api/subagents/{name}/wait", json={"timeout_seconds": 3})
    assert waited.status_code == 200
    assert waited.get_json()["status"] == "waiting_parent_approval"
    assert waited.get_json()["timed_out"] is False
    assert waited.get_json()["approval_id"] == approval["approval_id"]


# ---------------------------------------------------------------------------
# Approval queue + decision
# ---------------------------------------------------------------------------


def test_approval_queue_list_get_decide_and_result(web):
    view = _spawn_running(web, title="研究 B")
    name = view["name"]
    # Nothing is accepted while the child runs.
    assert web.client.get("/api/subagents/approvals").get_json()["approvals"] == []

    approval_payload = _finish(web, name)
    approval_id = approval_payload["approval_id"]
    assert approval_payload["kind"] == "completion"
    assert approval_payload["requires_human"] is False
    assert approval_payload["status"] == "pending"
    assert approval_payload["agent_title"] == "研究 B"
    assert "完成" in approval_payload["result_preview"]

    listed = web.client.get("/api/subagents/approvals").get_json()
    assert [row["approval_id"] for row in listed["approvals"]] == [approval_id]
    assert isinstance(listed["server_time"], float)
    assert web.client.get("/api/subagents/approvals?requires_human=0").get_json()["approvals"]
    assert web.client.get("/api/subagents/approvals?requires_human=1").get_json()["approvals"] == []

    single = web.client.get(f"/api/subagents/approvals/{approval_id}")
    assert single.status_code == 200 and single.get_json()["approval"]["agent_name"] == name

    # result is NOT accepted before the parent decides
    pending_result = web.client.get(f"/api/subagents/{name}/result").get_json()
    assert pending_result["accepted"] is False
    assert pending_result["approval"]["status"] == "pending"

    # validation
    assert web.client.post(f"/api/subagents/approvals/{approval_id}", json={"approve": "yes"}).status_code == 400
    assert web.client.post(f"/api/subagents/approvals/{approval_id}", json={"approve": True, "actor": "robot"}).status_code == 400
    assert web.client.post("/api/subagents/approvals/sap_missing", json={"approve": True}).status_code == 404
    assert web.client.get("/api/subagents/approvals/sap_missing").status_code == 404

    decided = web.client.post(
        f"/api/subagents/approvals/{approval_id}",
        json={"approve": True, "reason": "结论可用", "decided_by": "lead"},
    )
    assert decided.status_code == 200, decided.get_json()
    body = decided.get_json()
    assert body["approval"]["status"] == "approved"
    assert body["approval"]["decided_by"] == "lead"
    assert body["approval"]["decision_role"] == "parent"
    assert body["approval"]["decision_reason"] == "结论可用"
    assert body["approval"]["decided_at"] is not None
    assert body["subagent"]["status"] == "approved"
    assert body["subagent"]["approval_decision"] == "approved"
    assert body["continued"] is False
    assert body["idempotent"] is False

    accepted = web.client.get(f"/api/subagents/{name}/result").get_json()
    assert accepted["accepted"] is True
    assert "完成" in accepted["result_text"]
    assert web.client.get("/api/subagents/approvals").get_json()["approvals"] == []
    assert [row["approval_id"] for row in web.client.get("/api/subagents/approvals?status=approved").get_json()["approvals"]] == [approval_id]
    assert len(web.client.get("/api/subagents/approvals?status=all").get_json()["approvals"]) == 1

    # idempotent repeat; opposite decision is a conflict
    again = web.client.post(f"/api/subagents/approvals/{approval_id}", json={"approve": True})
    assert again.status_code == 200 and again.get_json()["idempotent"] is True
    conflict = web.client.post(f"/api/subagents/approvals/{approval_id}", json={"approve": False})
    assert conflict.status_code == 409
    assert conflict.get_json()["code"] == "ERR_APPROVAL_STATE"

    # close -> done
    closed = web.client.post(f"/api/subagents/{name}/close", json={})
    assert closed.status_code == 200 and closed.get_json()["subagent"]["status"] == "done"


def test_human_required_high_risk_gate_over_http(web):
    view = _spawn_running(web, title="高风险任务", metadata={"high_risk": True})
    name = view["name"]
    approval = _finish(web, name)
    assert approval["requires_human"] is True
    assert approval["kind"] == "high_risk"
    assert web.client.get("/api/subagents/approvals?requires_human=1").get_json()["approvals"][0]["approval_id"] == approval["approval_id"]

    # parent-role decision is refused with 409 and leaves the approval pending
    refused = web.client.post(
        f"/api/subagents/approvals/{approval['approval_id']}",
        json={"approve": True, "actor": "parent", "reason": "父代理尝试"},
    )
    assert refused.status_code == 409
    assert refused.get_json()["code"] == "ERR_HUMAN_APPROVAL_REQUIRED"
    assert len(web.client.get("/api/subagents/approvals").get_json()["approvals"]) == 1
    assert web.client.get(f"/api/subagents/{name}/result").get_json()["accepted"] is False

    # human-role decision settles it and is audited as human
    decided = web.client.post(
        f"/api/subagents/approvals/{approval['approval_id']}",
        json={"approve": True, "actor": "human", "decided_by": "operator", "reason": "用户已确认"},
    )
    assert decided.status_code == 200
    body = decided.get_json()
    assert body["approval"]["status"] == "approved"
    assert body["approval"]["decision_role"] == "human"
    assert body["approval"]["decided_by"] == "operator"
    assert body["subagent"]["status"] == "approved"
    assert web.client.get(f"/api/subagents/{name}/result").get_json()["accepted"] is True

    audit = web.client.get(f"/api/subagents/audit?agent={name}&limit=100").get_json()["audit"]
    actions = [row["action"] for row in audit]
    assert "approval.blocked" in actions
    assert "approval.decided" in actions


# ---------------------------------------------------------------------------
# Reject + feedback + continue / close
# ---------------------------------------------------------------------------


def test_reject_feedback_continue_via_http(web):
    view = _spawn_running(web, title="摘要")
    name = view["name"]
    first = _finish(web, name)

    # reject with feedback + continue: attempt 2 runs, then a new approval appears
    web.runner.block(name)
    rejected = web.client.post(
        f"/api/subagents/approvals/{first['approval_id']}",
        json={"approve": False, "reason": "缺少来源", "feedback": "请补充来源",
              "continue_child": True, "actor": "parent"},
    )
    assert rejected.status_code == 200, rejected.get_json()
    body = rejected.get_json()
    assert body["approval"]["status"] == "rejected"
    assert body["approval"]["feedback"] == "请补充来源"
    assert body["continued"] is True
    assert body["subagent"]["status"] in {"queued", "running"}
    web.runner.wait_started(name)
    wait_until(lambda: len(web.runner.tasks[name]) == 2)
    assert web.runner.tasks[name][1].feedback == ["请补充来源"]
    assert web.runner.tasks[name][1].attempt == 2

    web.runner.release_agent(name)
    wait_until(lambda: web.manager.store.get_subagent(name)["status"] == "waiting_parent_approval")
    second = web.client.get("/api/subagents/approvals").get_json()["approvals"]
    assert len(second) == 1 and second[0]["approval_id"] != first["approval_id"]
    assert second[0]["agent_name"] == name
    approved = web.client.post(
        f"/api/subagents/approvals/{second[0]['approval_id']}", json={"approve": True})
    assert approved.status_code == 200
    assert approved.get_json()["subagent"]["status"] == "approved"

    # second child: plain reject -> rejected; continue via /continue; then close
    other = _spawn_running(web, title="任务二")
    approval2 = _finish(web, other["name"])
    rejected2 = web.client.post(
        f"/api/subagents/approvals/{approval2['approval_id']}",
        json={"approve": False, "reason": "再想想", "feedback": "换个角度"},
    )
    assert rejected2.status_code == 200
    assert rejected2.get_json()["subagent"]["status"] == "rejected"
    assert rejected2.get_json()["continued"] is False
    web.runner.block(other["name"])
    continued = web.client.post(
        f"/api/subagents/{other['name']}/continue", json={"feedback": "换个角度重写"})
    assert continued.status_code == 200
    assert continued.get_json()["subagent"]["status"] in {"queued", "running"}
    web.runner.release_agent(other["name"])
    wait_until(lambda: web.manager.store.get_subagent(other["name"])["status"] == "waiting_parent_approval")
    approval3 = web.client.get(f"/api/subagents/approvals?agent={other['name']}").get_json()["approvals"][0]
    web.client.post(f"/api/subagents/approvals/{approval3['approval_id']}", json={"approve": False, "reason": "不要了"})
    closed = web.client.post(f"/api/subagents/{other['name']}/close", json={"reason": "关闭"})
    assert closed.status_code == 200 and closed.get_json()["subagent"]["status"] == "done"


# ---------------------------------------------------------------------------
# Action routes
# ---------------------------------------------------------------------------


def test_action_routes_send_pause_resume_interrupt_retry_cancel(web):
    view = _spawn_running(web, title="动作")
    name = view["name"]

    sent = web.client.post(f"/api/subagents/{name}/messages", json={"text": "请先看 docs"})
    assert sent.status_code == 200
    assert sent.get_json()["delivered"] is True
    wait_until(lambda: web.runner.steers.get(name) == ["请先看 docs"])
    messages = web.client.get(f"/api/subagents/{name}/messages").get_json()
    assert messages["agent"] == name
    assert [row["text"] for row in messages["messages"]] == ["请先看 docs"]
    assert messages["messages"][0]["delivered_at"] is not None

    # /send alias accepts {"message": ...}
    alias = web.client.post(f"/api/subagents/{name}/send", json={"message": "第二个指令"})
    assert alias.status_code == 200 and alias.get_json()["delivered"] is True
    wait_until(lambda: len(web.runner.steers.get(name, [])) == 2)

    paused = web.client.post(f"/api/subagents/{name}/pause", json={})
    assert paused.status_code == 200 and paused.get_json()["subagent"]["status"] == "waiting"
    resumed = web.client.post(f"/api/subagents/{name}/resume", json={})
    assert resumed.status_code == 200 and resumed.get_json()["subagent"]["status"] == "running"

    interrupted = web.client.post(f"/api/subagents/{name}/interrupt", json={"reason": "先停一下"})
    assert interrupted.status_code == 200
    assert interrupted.get_json()["subagent"]["status"] == "interrupted"
    web.runner.wait_finished(name)
    # idempotent interrupt
    again = web.client.post(f"/api/subagents/{name}/interrupt", json={})
    assert again.status_code == 200 and again.get_json()["subagent"]["status"] == "interrupted"

    web.runner.block(name)
    retried = web.client.post(f"/api/subagents/{name}/retry", json={"feedback": "继续"})
    assert retried.status_code == 200
    assert retried.get_json()["subagent"]["status"] in {"queued", "running"}
    web.runner.wait_started(name)
    wait_until(lambda: len(web.runner.tasks[name]) == 2)

    cancelled = web.client.post(f"/api/subagents/{name}/cancel", json={"reason": "不需要了"})
    assert cancelled.status_code == 200 and cancelled.get_json()["subagent"]["status"] == "cancelled"
    repeated = web.client.post(f"/api/subagents/{name}/cancel", json={})
    assert repeated.status_code == 200 and repeated.get_json()["subagent"]["status"] == "cancelled"
    # cancelled children reject steering/retry/pause with 409
    assert web.client.post(f"/api/subagents/{name}/messages", json={"text": "x"}).status_code == 409
    assert web.client.post(f"/api/subagents/{name}/retry", json={}).status_code == 409
    assert web.client.post(f"/api/subagents/{name}/pause", json={}).status_code == 409

    audit = web.client.get(f"/api/subagents/audit?agent={name}&limit=200").get_json()["audit"]
    actions = [row["action"] for row in audit]
    for expected in ("spawn", "start", "message.steer", "message.delivered", "pause",
                     "resume", "interrupt", "retry", "cancel"):
        assert expected in actions, (expected, actions)

    # CSRF still applies to action POSTs
    bare = web.app.test_client()
    bare.get("/api/session")
    assert bare.post(f"/api/subagents/{name}/cancel", json={}).status_code == 403


def test_validation_limits_and_not_found(web):
    assert web.client.post("/api/subagents", json={}).status_code == 400
    empty = web.client.post("/api/subagents", json={"prompt": "  "})
    assert empty.status_code == 400 and empty.get_json()["code"] == "ERR_SUBAGENT_VALIDATION"
    missing = web.client.get("/api/subagents/parent/missing")
    assert missing.status_code == 404 and missing.get_json()["code"] == "ERR_SUBAGENT_NOT_FOUND"
    assert web.client.post("/api/subagents/parent/missing/interrupt", json={}).status_code == 404
    assert web.client.post("/api/subagents/parent/missing/wait", json={"timeout_seconds": 0}).status_code == 404

    # shared capacity -> 409 ERR_SUBAGENT_MAX_ACTIVE
    web.manager.max_active = 2
    a = _spawn_running(web, title="A")
    b = _spawn_running(web, title="B")
    over = web.client.post("/api/subagents", json={"prompt": "第三个", "title": "C"})
    assert over.status_code == 409
    assert over.get_json()["code"] == "ERR_SUBAGENT_MAX_ACTIVE"
    # maxDepth -> 409 ERR_SUBAGENT_MAX_DEPTH
    deep = web.client.post("/api/subagents", json={"prompt": "孙任务", "parent": a["name"], "title": "deep"})
    assert deep.status_code == 409
    assert deep.get_json()["code"] == "ERR_SUBAGENT_MAX_DEPTH"
    # invalid name -> 400
    bad_name = web.client.post("/api/subagents", json={"prompt": "x", "parent": "parent", "name": "Bad Name"})
    assert bad_name.status_code == 400 and bad_name.get_json()["code"] == "ERR_SUBAGENT_NAME"
    # free a slot, then check duplicate name -> 409
    web.manager.cancel(b["name"])
    dup = web.client.post("/api/subagents", json={"prompt": "x", "parent": "parent", "name": "fixed"})
    assert dup.status_code == 201
    web.runner.wait_started(dup.get_json()["subagent"]["name"])
    dup2 = web.client.post("/api/subagents", json={"prompt": "x", "parent": "parent", "name": "fixed"})
    assert dup2.status_code == 409 and dup2.get_json()["code"] == "ERR_SUBAGENT_NAME_EXISTS"
    assert a["name"].startswith("parent/") and b["name"].startswith("parent/")


# ---------------------------------------------------------------------------
# Restart recovery through the API
# ---------------------------------------------------------------------------


def test_restart_recovery_and_pending_approval_survive_via_api(web):
    from partner.web.subagent_api import install_subagent_manager

    orphan = _spawn_running(web, title="运行中")
    waiting = _spawn_running(web, title="待审批")
    web.runner.release_agent(waiting["name"])
    wait_until(lambda: web.manager.store.get_subagent(waiting["name"])["status"] == "waiting_parent_approval")
    approval = web.client.get("/api/subagents/approvals").get_json()["approvals"][0]

    # simulated crash + restart: a fresh manager on the same workspace
    web.manager.crash()
    web.runner.release_all()
    new_runner = FakeRunner()
    new_manager = SubagentManager(web.workspace, runner=new_runner, max_active=8)
    install_subagent_manager(web.workspace, new_manager)
    try:
        listed = web.client.get("/api/subagents").get_json()
        by_name = {row["name"]: row for row in listed["subagents"]}
        assert by_name[orphan["name"]]["status"] == "interrupted"
        assert "orphaned" in by_name[orphan["name"]]["error"]
        assert by_name[waiting["name"]]["status"] == "waiting_parent_approval"
        # pending approval survived the restart and can be decided over HTTP
        pending = web.client.get("/api/subagents/approvals").get_json()["approvals"]
        assert [row["approval_id"] for row in pending] == [approval["approval_id"]]
        decided = web.client.post(
            f"/api/subagents/approvals/{approval['approval_id']}",
            json={"approve": True, "actor": "parent", "reason": "重启后审批"},
        )
        assert decided.status_code == 200
        assert decided.get_json()["subagent"]["status"] == "approved"
        # orphan is retryable over HTTP
        new_runner.block(orphan["name"])
        retried = web.client.post(f"/api/subagents/{orphan['name']}/retry", json={"feedback": "重试"})
        assert retried.status_code == 200
        assert retried.get_json()["subagent"]["status"] in {"queued", "running"}
        new_runner.wait_started(orphan["name"])
        new_runner.release_agent(orphan["name"])
        wait_until(lambda: new_manager.store.get_subagent(orphan["name"])["status"] == "waiting_parent_approval")
        # audit trail across restart
        audit = web.client.get("/api/subagents/audit?limit=200").get_json()["audit"]
        actions = [row["action"] for row in audit]
        assert "recover.orphan" in actions and "approval.decided" in actions
    finally:
        new_runner.release_all()
        new_manager.shutdown(stop_workers=True)
