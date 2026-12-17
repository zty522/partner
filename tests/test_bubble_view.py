"""U4/U5: unified BubbleView projection (record layer -> pure view)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.web import bubble_view
from partner.web import chat as chat_store


def _record(**overrides):
    base = {"message_id": "msg_1", "role": "assistant", "text": "hello",
            "ts": "2026-12-15T00:00:00+00:00", "status": "done", "extra": {}}
    base.update(overrides)
    return base


def _assert_schema(view):
    assert view["schema_version"] == 1
    for key in ("message_id", "role", "flow_type", "title", "final_text", "text", "ts",
                "status", "error", "elapsed", "model", "steps", "progress", "artifacts",
                "attachments", "images", "cua", "job_id", "kind", "extra"):
        assert key in view, key
    assert view["flow_type"] in bubble_view.FLOW_TYPES
    assert view["status"] in bubble_view.STATUSES
    assert isinstance(view["steps"], list) and isinstance(view["artifacts"], list)
    assert isinstance(view["attachments"], list) and isinstance(view["images"], list)
    assert isinstance(view["progress"], dict)
    assert isinstance(view["extra"], dict)


def test_legacy_direct_without_extra_projects_to_direct():
    view = bubble_view.project_bubble(_record(role="user", text="hi", extra=None))
    _assert_schema(view)
    assert view["flow_type"] == "direct"
    assert view["final_text"] == "hi" and view["text"] == "hi"
    assert view["steps"] == [] and view["artifacts"] == [] and view["cua"] is None
    assert view["status"] == "done" and view["job_id"] == ""


def test_legacy_work_with_steps_artifacts_progress():
    record = _record(
        status="done", text="工作已完成。结果如下",
        extra={
            "kind": "work", "job_id": "job_x", "model": "deepseek-flash",
            "elapsed_seconds": 12.34,
            "steps": [{"ts": "t0", "label": "计划", "detail": "d", "status": "ok",
                       "event_id": "evt_1", "raw_detail": "raw"}],
            "artifacts": [
                {"artifact_id": "art_1", "name": "报告.md", "kind": "report_markdown",
                 "download_url": "/api/artifacts/art_1/download", "size_bytes": 10, "path": "/x/报告.md"},
                {"name": "图.png", "kind": "image", "url": "/api/artifacts/art_2/download",
                 "sha256": "abc"},
            ],
            "progress": {"status": "completed", "current_event_id": "evt_2",
                         "completed_events": 3},
            "presentation": {"answer": "最终答案", "findings": "f", "sources": []},
            "custom_unknown": {"kept": True},
        },
    )
    view = bubble_view.project_bubble(record)
    _assert_schema(view)
    assert view["flow_type"] == "iteration"
    assert view["kind"] == "work"
    assert view["model"] == "deepseek-flash" and view["elapsed"] == 12.3
    assert view["progress"] == {"status": "completed", "current_event_id": "evt_2",
                                "completed_events": 3, "phase_label": ""}
    assert view["steps"][0]["label"] == "计划" and view["steps"][0]["raw_detail"] == "raw"
    assert view["steps"][0]["kind"] == "step"
    assert view["artifacts"][0]["name"] == "报告.md"
    assert view["artifacts"][0]["url"] == "/api/artifacts/art_1/download"
    assert view["artifacts"][1]["sha256"] == "abc"
    assert [im["url"] for im in view["images"]] == ["/api/artifacts/art_2/download"]
    assert view["extra"]["custom_unknown"] == {"kept": True}
    assert view["extra"]["presentation"]["answer"] == "最终答案"
    # projection must not mutate the record
    assert record["extra"]["steps"][0]["label"] == "计划"


def test_cua_trace_actions_approvals_screenshots_and_attachments():
    actions = [
        {"action_id": "act_1", "app": "notepad", "action": "type", "status": "done",
         "decision": "approved", "screenshot_sha256": "sha1", "finished_at": 100,
         "elapsed_ms": 12.5, "result": "typed"},
        {"action_id": "act_2", "app": "desktop", "action": "screenshot", "status": "pending",
         "decision": ""},
    ]
    record = _record(
        role="assistant", flow_type="computer_use", text="我看到了屏幕",
        extra={
            "kind": "chat", "cua": {"session_id": "cua:msg_1", "actions": actions},
            "attachments": [
                {"name": "upload.png", "size": 2607, "content_type": "image/png",
                 "is_image": True, "url": "/api/chat/conv_1/uploads/upload.png",
                 "sha256": "att_sha"},
                {"name": "doc.pdf", "size": 8, "content_type": "application/pdf",
                 "is_image": False, "url": "/api/chat/conv_1/uploads/doc.pdf"},
            ],
        },
    )
    view = bubble_view.project_bubble(record)
    _assert_schema(view)
    assert view["flow_type"] == "computer_use"
    assert view["cua"]["session_id"] == "cua:msg_1"
    assert [a["action_id"] for a in view["cua"]["actions"]] == ["act_1", "act_2"]
    assert [a["action_id"] for a in view["cua"]["approvals"]] == ["act_2"]
    assert view["cua"]["actions"][0]["screenshot_url"].startswith("/api/cua/actions/act_1/screenshot")
    assert view["cua"]["actions"][0]["elapsed_ms"] == 12.5
    # CUA screenshots are also materialised as downloadable bubble attachments
    # (the user asked for the screenshot both in the message body and as 附件).
    assert [a["name"] for a in view["attachments"]] == ["upload.png", "doc.pdf", "notepad-type.png"]
    assert view["attachments"][0]["is_image"] is True
    cua_attachment = view["attachments"][2]
    assert cua_attachment["source"] == "cua"
    assert cua_attachment["action_id"] == "act_1"
    assert cua_attachment["is_image"] is True
    assert cua_attachment["content_type"] == "image/png"
    assert cua_attachment["url"].startswith("/api/cua/actions/act_1/screenshot")
    sources = [(im["source"], im["url"]) for im in view["images"]]
    assert ("attachment", "/api/chat/conv_1/uploads/upload.png") in sources
    assert any(src == "cua" and "/api/cua/actions/" in url for src, url in sources)
    assert len(view["images"]) == 2  # attachment image + act_1 screenshot (act_2 has no URL yet)


def test_guard_and_evolution_flow_inference():
    record = _record(extra={"kind": "evolution", "queue_id": "q1", "production_effective": False})
    view = bubble_view.project_bubble(record)
    _assert_schema(view)
    assert view["flow_type"] == "guard"
    # explicit flow_type wins over kind=chat (unified-core writes this for guard)
    view2 = bubble_view.project_bubble(_record(extra={"kind": "chat", "flow_type": "self_evolution_guard"}))
    assert view2["flow_type"] == "guard"
    # direct flow_type from unified-core
    view3 = bubble_view.project_bubble(_record(extra={"kind": "chat", "flow_type": "direct_answer"}))
    assert view3["flow_type"] == "direct"
    view4 = bubble_view.project_bubble(_record(extra={"kind": "work", "flow_type": "quick_action"}))
    assert view4["flow_type"] == "iteration"


def test_missing_job_degrades_gracefully(tmp_path):
    ws = tmp_path / "ws"
    (ws / "state" / "application" / "jobs").mkdir(parents=True)
    record = _record(status="running", text="处理中",
                     extra={"kind": "work", "job_id": "job_missing", "steps": [
                         {"ts": "t", "label": "步骤", "detail": "d", "status": "ok"}]})
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_schema(view)
    assert view["flow_type"] == "iteration"
    assert view["status"] == "running"
    assert view["job_id"] == "job_missing"
    assert view["extra"]["job_missing"] is True
    assert len(view["steps"]) == 1 and view["artifacts"] == []


def test_job_and_flow_and_run_log_fallback_steps(tmp_path):
    ws = tmp_path / "ws"
    jobs_dir = ws / "state" / "application" / "jobs"
    flows_dir = ws / "state" / "event_flows"
    logs_dir = ws / "state" / "run_logs" / "job_1"
    jobs_dir.mkdir(parents=True)
    flows_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)
    (jobs_dir / "job_1.json").write_text(json.dumps({
        "job_id": "job_1", "flow_id": "flow_1", "flow_type": "project_iteration",
        "status": "completed", "title": "任务标题", "error": "",
        "started_at": "2026-12-15T00:00:00+00:00",
        "finished_at": "2026-12-15T00:00:10+00:00",
        "current_event_id": "evt_2", "completed_event_ids": ["e1", "e2"],
        "metadata": {"model": "m1"},
    }), encoding="utf-8")
    (flows_dir / "flow_1.json").write_text(json.dumps({
        "flow_id": "flow_1", "flow_type": "project_iteration", "status": "completed",
        "completed_node_ids": ["plan", "execute"], "node_event_ids": {"plan": "e1", "execute": "e2"},
        "node_summaries": {"plan": {"status": "completed", "summary": "plan done"},
                           "execute": {"status": "completed", "summary": "exec done"}},
    }), encoding="utf-8")
    events = [
        {"at": "t1", "kind": "run_intake", "job_id": "job_1"},
        {"at": "t2", "kind": "event", "node_id": "plan", "event_type": "project.plan_propose",
         "phase": "finished", "status": "completed", "event_id": "e1", "duration_ms": 12,
         "input": {"huge": "x" * 5000}, "output": {"secret": "do-not-leak"}},
        {"at": "t3", "kind": "event", "node_id": "execute", "event_type": "project.action_execute",
         "phase": "finished", "status": "completed", "event_id": "e2", "duration_ms": 34},
    ]
    (logs_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    record = _record(extra={"kind": "work", "job_id": "job_1"})
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_schema(view)
    assert view["flow_type"] == "iteration"
    assert view["title"] == "任务标题"
    assert view["elapsed"] == 10.0 and view["model"] == "m1"
    assert [s["kind"] for s in view["steps"]] == ["event", "event"]
    assert view["steps"][0]["event_id"] == "e1" and view["steps"][0]["ts"] == "t2"
    assert "do-not-leak" not in json.dumps(view) and "x" * 100 not in json.dumps(view)
    assert view["progress"]["completed_events"] == 2
    # flow_state fallback when no run_log
    (logs_dir / "events.jsonl").unlink()
    view2 = bubble_view.project_bubble(record, workspace=ws)
    assert [s["kind"] for s in view2["steps"]] == ["flow_node", "flow_node"]
    assert view2["steps"][0]["event_id"] == "e1"


def test_explicit_flow_state_argument_and_unknown_passthrough():
    flow = {"flow_id": "f", "flow_type": "project_iteration", "status": "running",
            "completed_node_ids": ["a"], "node_summaries": {"a": {"status": "completed", "summary": "s"}}}
    record = _record(extra={"kind": "work", "job_id": "job_y"}, unknown_top="value")
    view = bubble_view.project_bubble(record, flow_state=flow)
    _assert_schema(view)
    assert view["steps"][0]["kind"] == "flow_node"
    assert view["extra"]["unknown_top"] == "value"
    assert view["extra"]["job_missing"] is True  # job_y not supplied and no workspace


def test_project_conversation_batch_and_api_shape(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    ws = tmp_path / "ws"
    (ws / "state" / "application" / "jobs").mkdir(parents=True)
    (ws / "state" / "application" / "jobs" / "job_api.json").write_text(json.dumps({
        "job_id": "job_api", "flow_type": "quick_action", "status": "running",
        "title": "批量任务", "created_at": now, "updated_at": now, "started_at": now,
    }), encoding="utf-8")
    conversation = {
        "conversation_id": "conv_0123456789ab", "title": "T", "created_at": now, "updated_at": now,
        "messages": [
            {"message_id": "m1", "role": "user", "text": "hi", "ts": now, "status": "done"},
            {"message_id": "m2", "role": "assistant", "text": "排队中", "ts": now,
             "status": "running", "extra": {"kind": "work", "job_id": "job_api"}},
        ],
    }
    projected = bubble_view.project_conversation(conversation, workspace=ws)
    assert projected["conversation_id"] == "conv_0123456789ab" and projected["count"] == 2
    assert projected["messages"][0]["flow_type"] == "direct"
    assert projected["messages"][1]["flow_type"] == "iteration"
    assert projected["messages"][1]["status"] == "running"
    assert projected["messages"][1]["title"] == "批量任务"

    # /api/chat/<id> returns legacy fields + messages[].bubble, both running and final
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(ws))
    from partner.web.app import create_app
    app = create_app(workspace_root=str(ws))
    app.config["TESTING"] = True
    # Write the running turn after app startup recovery, so it stays "running"
    # exactly as a newly submitted turn would in the live server.
    (ws / "conversations").mkdir(parents=True)
    (ws / "conversations" / "conv_0123456789ab.json").write_text(json.dumps(conversation), encoding="utf-8")
    client = app.test_client()
    session = client.get("/api/session")
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    response = client.get("/api/chat/conv_0123456789ab")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["bubble_schema_version"] == 1
    rows = payload["messages"]
    assert [r["message_id"] for r in rows] == ["m1", "m2"]
    assert all("bubble" in r for r in rows)
    assert rows[1]["bubble"]["flow_type"] == "iteration"
    assert rows[1]["bubble"]["status"] == "running"
    # legacy fields preserved for old clients
    assert rows[1]["extra"]["job_id"] == "job_api"
    assert rows[1]["job_id"] == "job_api"
    # final state projects through the same function
    final = {"message_id": "m2", "role": "assistant", "text": "done!", "ts": "t3",
             "status": "done", "extra": {"kind": "work", "job_id": "job_api"}}
    view = bubble_view.project_bubble(final, workspace=ws)
    assert view["status"] == "done" and view["final_text"] == "done!"


def test_projection_does_not_modify_input_or_leak_unknown_text():
    record = _record(extra={"kind": "work", "job_id": "j", "steps": [{"label": "L", "detail": "D"}]})
    before = json.dumps(record, ensure_ascii=False, sort_keys=True)
    bubble_view.project_bubble(record)
    assert json.dumps(record, ensure_ascii=False, sort_keys=True) == before


def test_history_shape_fixtures_project_without_failures():
    fixture = Path(__file__).parent / "fixtures" / "bubble_history_shapes.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    assert data["count"] >= 4
    for item in data["records"]:
        view = bubble_view.project_bubble(item["record"], flow_state=item.get("flow_state"))
        _assert_schema(view)
        assert view["flow_type"] == item["expected_flow_type"]
        assert view["status"] == item["expected_status"]


def test_cua_artifact_server_paths_are_sanitized_from_bubble_text():
    """Old/new replies must not leak server artifact paths to the user."""
    raw = (
        "截图可在工具输出记录的路径找到：\n"
        "`/srv/demo/partner_workspace/state/cua/artifacts/act_5a61df42f3c7.png`（2560×1440）\n"
        "另见 state/cua/artifacts/act_other.png 与 C:\\ws\\state\\cua\\artifacts\\act_win.png"
    )
    record = _record(
        role="assistant", flow_type="computer_use", text=raw,
        extra={"kind": "chat", "cua": {"session_id": "cua:msg_1", "actions": []}},
    )
    view = bubble_view.project_bubble(record)
    _assert_schema(view)
    assert "/srv/demo" not in view["text"]
    assert "state/cua/artifacts" not in view["text"]
    assert "state\\cua\\artifacts" not in view["text"]
    assert "截图（见下方图片/附件）" in view["text"]
    assert view["final_text"] == view["text"]
    # Non-CUA text is untouched.
    plain = bubble_view.project_bubble(_record(role="assistant", flow_type="direct", text="普通回答 state/cua/artifacts 示例"))
    assert "state/cua/artifacts" in plain["text"]
