"""Structured bubble trace: plan blocks + flow boxes + events (2026-12-17).

Covers run_log/event_flows projection (direct, computer_use, iteration,
multi-flow), lifecycle suppression, legacy steps/cua fallback, unknown labels,
missing flow files, running/failed events, JSON safety and real-workspace
read-only projection.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from partner.web import bubble_view

# Real workspace is discovered without a hard-coded user path; tests skip when
# it is absent (CI / fresh clones).
REAL_WORKSPACE = Path(
    os.environ.get("PARTNER_WORKSPACE") or (Path.home() / "partner_workspace")
)

PLAN_KEYS = {"at", "kind", "title", "text", "steps", "flows", "route", "reason", "goal"}
FLOW_KEYS = {
    "flow_id", "name", "flow_type", "version", "label", "status", "started_at",
    "finished_at", "duration_ms", "planned", "event_count", "events",
}
EVENT_KEYS = {
    "event_id", "event_type", "node_id", "label", "status", "started_at",
    "finished_at", "duration_ms", "attempt", "summary", "error", "detail",
}
LEGACY_KEYS = (
    "schema_version", "message_id", "role", "flow_type", "title", "final_text",
    "text", "ts", "status", "error", "elapsed", "model", "steps", "progress",
    "artifacts", "attachments", "images", "cua", "job_id", "kind", "extra",
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    path.write_text(text + "\n", encoding="utf-8")


def _row(at, phase, *, flow_id="", flow_type="", node_id="", event_id="",
         event_type="", status="", output=None, duration_ms=None, attempt=1,
         error=""):
    row = {
        "at": at, "kind": "event", "phase": phase, "flow_id": flow_id,
        "flow_type": flow_type, "node_id": node_id, "event_id": event_id,
        "event_type": event_type, "attempt": attempt, "status": status,
        "duration_ms": duration_ms, "error": error,
    }
    if output is not None:
        row["output"] = output
    return row


def _pair(*, flow_id, flow_type, node_id, event_id, event_type,
          start, finish, duration_ms, status="completed", output=None,
          attempt=1):
    return [
        _row(start, "started", flow_id=flow_id, flow_type=flow_type,
             node_id=node_id, event_id=event_id, event_type=event_type,
             status="running", attempt=attempt),
        _row(finish, "finished", flow_id=flow_id, flow_type=flow_type,
             node_id=node_id, event_id=event_id, event_type=event_type,
             status=status, duration_ms=duration_ms, output=output,
             attempt=attempt),
    ]


def _record(job_id, *, text="完成", status="done", extra=None,
            ts="2026-12-16T01:00:00+00:00"):
    return {
        "message_id": f"msg_{job_id}",
        "role": "assistant",
        "text": text,
        "ts": ts,
        "status": status,
        "extra": {"job_id": job_id, **(extra or {})},
    }


def _write_workspace(ws: Path, *, job, events, flows=None):
    _write_json(ws / "state" / "application" / "jobs" / f"{job['job_id']}.json", job)
    _write_jsonl(ws / "state" / "run_logs" / job["job_id"] / "events.jsonl", events)
    for flow_id, flow in (flows or {}).items():
        _write_json(ws / "state" / "event_flows" / f"{flow_id}.json", flow)


def _flow_file(flow_id, flow_type, *, version="1.0.0", status="completed",
               selected_route="", node_summaries=None, node_outputs=None):
    return {
        "flow_id": flow_id,
        "flow_type": flow_type,
        "status": status,
        "definition_version": version,
        "selected_route": selected_route,
        "created_at": "2026-12-16T01:00:00+00:00",
        "updated_at": "2026-12-16T01:00:10+00:00",
        "completed_node_ids": [],
        "failed_node_ids": [],
        "skipped_node_ids": [],
        "ready_node_ids": [],
        "node_event_ids": {},
        "node_summaries": node_summaries or {},
        "node_outputs": node_outputs or {},
    }


def _assert_json_safe(view):
    encoded = json.dumps(view, ensure_ascii=False, allow_nan=False)
    for bad in ("do-not-leak", "NaN", "Infinity"):
        assert bad not in encoded, bad
    return encoded


def _assert_shape(view):
    for key in LEGACY_KEYS:
        assert key in view, key
    assert view["schema_version"] == 1
    assert view["trace_version"] == 1
    assert isinstance(view["plan"], list)
    assert isinstance(view["flows"], list)
    assert isinstance(view["trace"], list)
    assert isinstance(view["internal_flows"], list)
    for plan in view["plan"]:
        assert PLAN_KEYS <= set(plan), plan.keys()
        assert plan["kind"] in ("entry", "round", "route")
        assert isinstance(plan["steps"], list) and isinstance(plan["flows"], list)
        assert isinstance(plan["text"], str) and isinstance(plan["title"], str)
    for flow in view["flows"] + view["internal_flows"]:
        assert FLOW_KEYS <= set(flow), flow.keys()
        assert isinstance(flow["planned"], bool)
        assert isinstance(flow["events"], list)
        assert flow["event_count"] == len(flow["events"])
        for event in flow["events"]:
            assert EVENT_KEYS <= set(event), event.keys()
            assert isinstance(event["attempt"], int)
            assert isinstance(event["detail"], dict)
            assert isinstance(event["label"], str) and event["label"]
            assert isinstance(event["status"], str)
            if "output_excerpt" in event["detail"]:
                assert len(event["detail"]["output_excerpt"]) <= 2000
            if event["error"]:
                assert event["detail"].get("error") == event["error"]
    for item in view["trace"]:
        assert set(item) == {"type", "plan"} if item["type"] == "plan" else {"type", "flow"}
        if item["type"] == "plan":
            assert item["plan"] in view["plan"]
        else:
            assert item["flow"] in view["flows"]
    assert view["plan"] == [item["plan"] for item in view["trace"] if item["type"] == "plan"]
    _assert_json_safe(view)


def _events(flow):
    return [event["event_type"] for event in flow["events"]]


# ---------------------------------------------------------------------------
# a) direct_answer
# ---------------------------------------------------------------------------

def test_direct_answer_plan_flow_and_three_events(tmp_path):
    ws = tmp_path / "ws"
    t0 = "2026-12-16T01:00:00.000000+00:00"
    t1 = "2026-12-16T01:00:02.000000+00:00"
    job = {
        "job_id": "job_direct", "flow_id": "flow_direct", "flow_type": "direct_answer",
        "status": "completed", "title": "对话", "request": "解释协议版本",
        "started_at": "2026-12-16T01:00:02.000000+00:00",
        "finished_at": "2026-12-16T01:00:03.500000+00:00",
        "intent_contract": {"goal": ["解释协议版本"], "original_request": "解释协议版本"},
    }
    events = [
        {"at": t0, "kind": "run_intake", "job_id": "job_direct",
         "message": "解释协议版本", "flow_id": "flow_pre",
         "intent_contract": {"goal": ["解释协议版本"], "original_request": "解释协议版本"},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": t1, "kind": "flow_plan", "job_id": "job_direct",
         "flow_id": "flow_direct", "reason": "event_runtime_definition",
         "flow_plan": {"name": "direct_answer", "version": "1.4.0"}},
    ]
    events += _pair(
        flow_id="flow_direct", flow_type="direct_answer", node_id="compose",
        event_id="evt_reply", event_type="interaction.entry_reply",
        start="2026-12-16T01:00:02.100000+00:00",
        finish="2026-12-16T01:00:02.200000+00:00", duration_ms=100.0,
        output={"ok": True, "status": "completed", "answer": "协议版本是规范迭代的编号。",
                "message": "协议版本是规范迭代的编号。", "summary": "协议版本是规范迭代的编号。"},
    )
    events += _pair(
        flow_id="flow_direct", flow_type="direct_answer", node_id="send",
        event_id="evt_send", event_type="delivery.send_text",
        start="2026-12-16T01:00:02.200000+00:00",
        finish="2026-12-16T01:00:02.400000+00:00", duration_ms=200.0,
        output={"ok": True, "status": "completed", "message": "协议版本是规范迭代的编号。",
                "summary": "消息已写入 Web 运行详情"},
    )
    events += _pair(
        flow_id="flow_direct", flow_type="direct_answer", node_id="delivery_verify",
        event_id="evt_verify", event_type="delivery.verify",
        start="2026-12-16T01:00:02.400000+00:00",
        finish="2026-12-16T01:00:02.600000+00:00", duration_ms=200.0,
        output={"ok": True, "status": "completed", "summary": "渠道已确认交付"},
    )
    events.append({"at": "2026-12-16T01:00:03.000000+00:00", "kind": "job_terminal",
                   "job_id": "job_direct", "status": "completed",
                   "flow_id": "flow_direct", "flow_type": "direct_answer"})
    flows = {
        "flow_direct": _flow_file(
            "flow_direct", "direct_answer", version="1.4.0",
            node_summaries={
                "compose": {
                    "event_id": "evt_reply", "status": "completed",
                    "headline": "协议版本是规范迭代的编号。",
                    "outcome": "协议版本是规范迭代的编号。",
                    "claims": ["协议版本用于标识规范迭代"],
                    "evidence_refs": [{"ref": "ev_1"}],
                    "artifacts": [{"artifact_id": "art_1", "name": "说明.md"}],
                    "metrics": {"model_calls": 0},
                    "started_at": "2026-12-16T01:00:02.100000+00:00",
                    "finished_at": "2026-12-16T01:00:02.200000+00:00",
                    "duration_ms": 100.0,
                },
                "send": {"event_id": "evt_send", "status": "completed",
                         "headline": "消息已写入 Web 运行详情",
                         "outcome": "消息已写入 Web 运行详情"},
                "delivery_verify": {"event_id": "evt_verify", "status": "completed",
                                    "headline": "渠道已确认交付",
                                    "outcome": "渠道已确认交付"},
            },
        ),
    }
    _write_workspace(ws, job=job, events=events, flows=flows)

    view = bubble_view.project_bubble(_record("job_direct", text="协议版本是规范迭代的编号。",
                                              extra={"kind": "chat", "flow_type": "direct_answer"}),
                                     workspace=ws)
    _assert_shape(view)
    assert view["flow_type"] == "direct"

    # entry plan from flow_plan row + intent goal; no fabricated steps
    assert len(view["plan"]) == 1
    plan = view["plan"][0]
    assert plan["kind"] == "entry" and plan["title"] == "本轮计划"
    assert plan["at"] == t1
    assert plan["flows"] == ["direct_answer"]
    assert plan["goal"] == "解释协议版本"
    assert plan["steps"] == []
    # direct goal is the user's own message: entry text only names the flow (no repeated 目标)
    assert plan["text"] == "本轮计划：调用 flow direct_answer"
    assert "目标：" not in plan["text"]

    # one visible flow (no lifecycle), 3 events with labels/status/durations
    assert [flow["name"] for flow in view["flows"]] == ["direct_answer"]
    assert view["internal_flows"] == []
    flow = view["flows"][0]
    assert flow["flow_id"] == "flow_direct" and flow["flow_type"] == "direct_answer"
    assert flow["version"] == "1.4.0" and flow["label"] == "直接回复"
    assert flow["status"] == "completed" and flow["planned"] is True
    assert flow["event_count"] == 3
    assert flow["started_at"] == "2026-12-16T01:00:02.100000+00:00"
    assert flow["finished_at"] == "2026-12-16T01:00:02.600000+00:00"
    assert flow["duration_ms"] == 500.0
    assert _events(flow) == ["interaction.entry_reply", "delivery.send_text", "delivery.verify"]
    assert [event["label"] for event in flow["events"]] == ["生成回复", "发送", "送达确认"]
    assert [event["status"] for event in flow["events"]] == ["completed"] * 3
    assert [event["duration_ms"] for event in flow["events"]] == [100.0, 200.0, 200.0]
    assert [event["attempt"] for event in flow["events"]] == [1, 1, 1]
    reply, send, verify = flow["events"]
    assert reply["summary"] == "协议版本是规范迭代的编号。"
    assert reply["detail"]["answer"] == "协议版本是规范迭代的编号。"
    assert reply["detail"]["headline"] == "协议版本是规范迭代的编号。"
    assert reply["detail"]["claims"] == ["协议版本用于标识规范迭代"]
    assert reply["detail"]["evidence_refs"] == [{"ref": "ev_1"}]
    assert reply["detail"]["artifacts"] == [{"artifact_id": "art_1", "name": "说明.md"}]
    assert reply["detail"]["metrics"] == {"model_calls": 0}
    assert send["summary"] == "消息已写入 Web 运行详情"
    assert send["detail"]["text"] == "协议版本是规范迭代的编号。"
    assert send["detail"]["outcome"] == "消息已写入 Web 运行详情"
    assert verify["summary"] == "渠道已确认交付"
    assert verify["detail"]["outcome"] == "渠道已确认交付"
    assert "output_excerpt" in reply["detail"]

    assert [(item["type"]) for item in view["trace"]] == ["plan", "flow"]
    assert view["trace"][0]["plan"] == plan
    assert view["trace"][1]["flow"] == flow


# ---------------------------------------------------------------------------
# b) computer_use + lifecycle suppression + actions
# ---------------------------------------------------------------------------

def _cua_fixture(tmp_path, *, with_legacy_steps=False):
    ws = tmp_path / "ws"
    job = {
        "job_id": "job_cua", "flow_id": "flow_cua", "flow_type": "computer_use",
        "status": "completed", "title": "电脑操作", "request": "创建表格",
        "intent_contract": {"goal": ["创建表格"], "original_request": "创建表格"},
    }
    actions = [
        {"action_id": "act_1", "app": "notepad", "action": "type", "status": "done",
         "decision": "approved", "params_summary": {"text": "hello"},
         "result": "typed hello", "screenshot_sha256": "sha1", "finished_at": 1797315323.0,
         "elapsed_ms": 12.5},
        {"action_id": "act_2", "app": "desktop", "action": "screenshot", "status": "done",
         "decision": "approved", "params_summary": {},
         "result": "captured", "screenshot_url": "/api/cua/actions/act_2/screenshot?ts=9",
         "finished_at": 1797315328.0, "elapsed_ms": 30.0},
    ]
    events = [
        {"at": "2026-12-16T02:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_cua", "message": "创建表格", "flow_id": "flow_cua",
         "intent_contract": {"goal": ["创建表格"], "original_request": "创建表格"},
         "flow_plan": {"name": "computer_use", "version": "1.0.0"}},
        {"at": "2026-12-16T02:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_cua", "flow_id": "flow_cua",
         "flow_plan": {"name": "computer_use", "version": "1.0.0"}},
    ]
    # Lifecycle notification is logged first in real runs; it must be hidden.
    events += _pair(
        flow_id="notify_job_cua_abc", flow_type="lifecycle_notification", node_id="compose",
        event_id="evt_lifecycle_1", event_type="notification.lifecycle_compose",
        start="2026-12-16T02:00:01.100000+00:00",
        finish="2026-12-16T02:00:01.200000+00:00", duration_ms=10.0,
        output={"ok": True, "summary": "已收到你的任务"},
    )
    events += _pair(
        flow_id="notify_job_cua_abc", flow_type="lifecycle_notification", node_id="send",
        event_id="evt_lifecycle_2", event_type="delivery.send_text",
        start="2026-12-16T02:00:01.200000+00:00",
        finish="2026-12-16T02:00:01.300000+00:00", duration_ms=10.0,
        output={"ok": True, "summary": "消息已写入 Web 运行详情"},
    )
    cua_events = [
        ("understand", "evt_prepare", "computer_use.prepare", "02.100", "02.150", 50.0,
         {"ok": True, "status": "completed", "enabled": True, "session_id": "cua:msg_1",
          "summary": "电脑操作已启用"}),
        ("plan", "evt_plan", "computer_use.plan", "02.150", "02.250", 100.0,
         {"ok": True, "status": "completed", "plan": ["打开表格", "写入数据"],
          "summary": "规划完成", "session_id": "cua:msg_1"}),
        ("computer_use", "evt_run", "computer_use.run", "02.250", "02.750", 500.0,
         {"ok": True, "status": "completed", "answer": "已在桌面创建表格",
          "summary": "已在桌面创建表格", "actions": actions,
          "session_id": "cua:msg_1"}),
        ("verify", "evt_verify", "computer_use.verify", "02.750", "02.800", 50.0,
         {"ok": True, "status": "completed", "verified": True, "action_count": 2,
          "summary": "电脑操作已完成并核验动作/审计"}),
        ("compose", "evt_compose", "computer_use.compose", "02.800", "02.850", 50.0,
         {"ok": True, "status": "completed", "message": "已在桌面创建表格",
          "answer": "已在桌面创建表格", "summary": "已在桌面创建表格"}),
        ("send", "evt_send", "delivery.send_text", "02.850", "02.900", 50.0,
         {"ok": True, "status": "completed", "message": "已在桌面创建表格",
          "summary": "消息已写入 Web 运行详情"}),
        ("delivery_verify", "evt_delivery", "delivery.verify", "02.900", "02.950", 50.0,
         {"ok": True, "status": "completed", "summary": "渠道已确认交付"}),
    ]
    for node_id, event_id, event_type, start, finish, duration, output in cua_events:
        events += _pair(
            flow_id="flow_cua", flow_type="computer_use", node_id=node_id,
            event_id=event_id, event_type=event_type,
            start=f"2026-12-16T02:00:{start}000+00:00",
            finish=f"2026-12-16T02:00:{finish}000+00:00", duration_ms=duration,
            output=output,
        )
    events.append({"at": "2026-12-16T02:01:00.000000+00:00", "kind": "job_terminal",
                   "job_id": "job_cua", "status": "completed",
                   "flow_id": "flow_cua", "flow_type": "computer_use"})
    summaries = {
        "understand": {"event_id": "evt_prepare", "status": "completed",
                       "headline": "电脑操作已启用", "outcome": "电脑操作已启用"},
        "plan": {"event_id": "evt_plan", "status": "completed",
                 "headline": "规划完成", "outcome": "规划完成"},
        "computer_use": {"event_id": "evt_run", "status": "completed",
                         "headline": "已在桌面创建表格", "outcome": "已在桌面创建表格"},
        "verify": {"event_id": "evt_verify", "status": "completed",
                   "headline": "电脑操作已完成并核验动作/审计",
                   "outcome": "电脑操作已完成并核验动作/审计"},
        "compose": {"event_id": "evt_compose", "status": "completed",
                    "headline": "已在桌面创建表格", "outcome": "已在桌面创建表格"},
        "send": {"event_id": "evt_send", "status": "completed",
                 "headline": "消息已写入 Web 运行详情", "outcome": "消息已写入 Web 运行详情"},
        "delivery_verify": {"event_id": "evt_delivery", "status": "completed",
                            "headline": "渠道已确认交付", "outcome": "渠道已确认交付"},
    }
    flows = {"flow_cua": _flow_file("flow_cua", "computer_use", version="1.0.0",
                                    node_summaries=summaries,
                                    node_outputs={"computer_use": {"actions": actions}})}
    _write_workspace(ws, job=job, events=events, flows=flows)
    extra = {
        "kind": "chat",
        "flow_type": "computer_use",
        "cua": {"session_id": "cua:msg_1", "actions": actions},
        "artifacts": [{"artifact_id": "art_xlsx", "name": "excel-fix-verify.xlsx",
                       "kind": "file"}],
        "attachments": [{"name": "upload.png", "url": "/api/chat/conv_1/uploads/upload.png",
                         "is_image": True, "content_type": "image/png", "size": 10}],
    }
    if with_legacy_steps:
        extra["steps"] = [{"ts": "2026-12-16T02:00:02.000000+00:00", "label": "准备",
                           "detail": "电脑操作已启用", "status": "ok", "event_id": "evt_prepare"}]
    return ws, _record("job_cua", text="已在桌面创建表格", extra=extra)


def test_computer_use_flow_actions_and_lifecycle_suppression(tmp_path):
    ws, record = _cua_fixture(tmp_path)
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_shape(view)

    # Lifecycle flow is internal only: never in flows/trace/plan.
    assert [flow["name"] for flow in view["flows"]] == ["computer_use"]
    assert [flow["flow_type"] for flow in view["flows"]] == ["computer_use"]
    assert len(view["internal_flows"]) == 1
    internal = view["internal_flows"][0]
    assert internal["flow_type"] == "lifecycle_notification"
    assert internal["label"] == "生命周期通知"
    assert internal["event_count"] == 2 and internal["user_visible"] is False
    assert internal["planned"] is False
    assert all("notify" not in flow["name"] for flow in view["flows"])
    assert all(flow["flow_type"] != "lifecycle_notification" for flow in view["flows"])

    plan = view["plan"][0]
    assert plan["kind"] == "entry" and plan["title"] == "本轮计划"
    assert plan["flows"] == ["computer_use"]
    assert plan["steps"] == []
    assert plan["goal"] == "创建表格"
    assert plan["text"] == "本轮计划：调用 flow computer_use"
    assert "目标：" not in plan["text"]

    flow = view["flows"][0]
    assert flow["event_count"] == 7
    assert flow["version"] == "1.0.0" and flow["label"] == "电脑操作"
    assert flow["status"] == "completed" and flow["planned"] is True
    assert flow["duration_ms"] == 850.0
    assert _events(flow) == [
        "computer_use.prepare", "computer_use.plan", "computer_use.run",
        "computer_use.verify", "computer_use.compose", "delivery.send_text",
        "delivery.verify",
    ]
    assert [event["label"] for event in flow["events"]] == [
        "准备电脑操作", "规划电脑操作", "执行电脑操作", "验证电脑操作结果",
        "撰写结果", "发送", "送达确认",
    ]
    assert [event["node_id"] for event in flow["events"]] == [
        "understand", "plan", "computer_use", "verify", "compose", "send",
        "delivery_verify",
    ]
    # CUA actions live under computer_use.run.detail only, never as events.
    assert [event["event_type"] for event in flow["events"]].count("computer_use.run") == 1
    assert all(not event["detail"].get("actions")
               for event in flow["events"] if event["event_type"] != "computer_use.run")
    run = flow["events"][2]
    assert run["status"] == "completed"
    actions = run["detail"]["actions"]
    assert [action["action_id"] for action in actions] == ["act_1", "act_2"]
    assert actions[0]["params_summary"] == {"text": "hello"}
    assert actions[0]["result"] == "typed hello"
    assert actions[0]["screenshot_url"].startswith("/api/cua/actions/act_1/screenshot")
    assert actions[1]["screenshot_url"] == "/api/cua/actions/act_2/screenshot?ts=9"
    assert run["detail"]["cua_session_id"] == "cua:msg_1"
    assert run["detail"]["answer"] == "已在桌面创建表格"
    assert run["summary"] == "已在桌面创建表格"
    plan_event = flow["events"][1]
    assert plan_event["detail"]["plan"] == ["打开表格", "写入数据"]
    assert plan_event["detail"]["cua_session_id"] == "cua:msg_1"

    # Legacy compatibility fields stay populated.
    assert view["cua"]["session_id"] == "cua:msg_1"
    assert [action["action_id"] for action in view["cua"]["actions"]] == ["act_1", "act_2"]
    assert view["artifacts"][0]["name"] == "excel-fix-verify.xlsx"
    assert view["attachments"][0]["name"] == "upload.png"
    image_sources = {(image["source"], image["url"]) for image in view["images"]}
    assert ("attachment", "/api/chat/conv_1/uploads/upload.png") in image_sources
    assert any(source == "cua" and "/api/cua/actions/" in url for source, url in image_sources)

    assert [item["type"] for item in view["trace"]] == ["plan", "flow"]
    assert view["trace"][1]["flow"] == flow


# ---------------------------------------------------------------------------
# c) iteration: round_plan + route continue/complete
# ---------------------------------------------------------------------------

def _iteration_fixture(tmp_path, *, route="complete", next_goal="", plan_propose_only=False):
    ws = tmp_path / "ws"
    job = {
        "job_id": "job_iter", "flow_id": "flow_iter", "flow_type": "project_iteration",
        "status": "completed", "title": "任务执行", "request": "查看图片",
        "intent_contract": {"goal": ["查看图片"], "original_request": "查看图片"},
    }
    events = [
        {"at": "2026-12-16T03:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_iter", "message": "查看图片", "flow_id": "flow_iter",
         "intent_contract": {"goal": ["查看图片"], "original_request": "查看图片"},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T03:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_iter", "flow_id": "flow_iter",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    events += _pair(
        flow_id="flow_iter", flow_type="project_iteration", node_id="understand",
        event_id="evt_intent", event_type="interaction.intent_synthesize",
        start="2026-12-16T03:00:02.000000+00:00",
        finish="2026-12-16T03:00:02.050000+00:00", duration_ms=50.0,
        output={"summary": "查看图片", "semantic_output": {"goal": ["查看图片"]}},
    )
    if not plan_propose_only:
        events += _pair(
            flow_id="flow_iter", flow_type="project_iteration", node_id="round_plan",
            event_id="evt_round", event_type="supervise.round_plan",
            start="2026-12-16T03:00:02.100000+00:00",
            finish="2026-12-16T03:00:02.200000+00:00", duration_ms=100.0,
            output={"summary": "quick 档确定性规划完成（round 1）",
                    "semantic_output": {
                        "round": 1, "goal": "完成一次有界的本地操作：查看图片",
                        "flows": [{"flow": "project_iteration", "goal": "查看图片",
                                   "acceptance": ["执行并核验：查看图片"], "order": 1}],
                        "acceptance_criteria": ["执行并核验：查看图片"]}},
        )
    events += _pair(
        flow_id="flow_iter", flow_type="project_iteration", node_id="plan",
        event_id="evt_plan", event_type="project.plan_propose",
        start="2026-12-16T03:00:02.300000+00:00",
        finish="2026-12-16T03:00:02.400000+00:00", duration_ms=100.0,
        output={"summary": "执行并核验：查看图片", "semantic_output": {
            "selected": {"description": "执行并核验：查看图片",
                         "parameters": {"plan_steps": ["执行并核验：查看图片"]}}}},
    )
    candidates = [{"goal": next_goal}] if next_goal else []
    events += _pair(
        flow_id="flow_iter", flow_type="project_iteration", node_id="route",
        event_id="evt_route", event_type="core.route_next",
        start="2026-12-16T03:00:03.000000+00:00",
        finish="2026-12-16T03:00:03.200000+00:00", duration_ms=200.0,
        output={"summary": "route decision", "semantic_output": {
            "primary_route": route, "reason": "no deterministic trigger contract is fully satisfied",
            "next_event_candidates": candidates}},
    )
    events += _pair(
        flow_id="flow_iter", flow_type="project_iteration", node_id="send",
        event_id="evt_send", event_type="delivery.send_text",
        start="2026-12-16T03:00:03.300000+00:00",
        finish="2026-12-16T03:00:03.400000+00:00", duration_ms=100.0,
        output={"message": "已完成", "summary": "消息已写入 Web 运行详情"},
    )
    events.append({"at": "2026-12-16T03:00:04.000000+00:00", "kind": "job_terminal",
                   "job_id": "job_iter", "status": "completed",
                   "flow_id": "flow_iter", "flow_type": "project_iteration"})
    summaries = {
        "understand": {"event_id": "evt_intent", "status": "completed",
                       "headline": "查看图片", "outcome": "查看图片"},
        "plan": {"event_id": "evt_plan", "status": "completed",
                 "headline": "执行并核验：查看图片", "outcome": "执行并核验：查看图片"},
        "route": {"event_id": "evt_route", "status": "completed",
                  "headline": "route decision", "outcome": "route decision",
                  "next_event_candidates": candidates},
        "send": {"event_id": "evt_send", "status": "completed",
                 "headline": "消息已写入 Web 运行详情", "outcome": "消息已写入 Web 运行详情"},
    }
    if not plan_propose_only:
        summaries["round_plan"] = {"event_id": "evt_round", "status": "completed",
                                   "headline": "quick 档确定性规划完成（round 1）",
                                   "outcome": "quick 档确定性规划完成（round 1）"}
    flows = {"flow_iter": _flow_file(
        "flow_iter", "project_iteration", version="3.5.0", selected_route=route,
        node_summaries=summaries)}
    _write_workspace(ws, job=job, events=events, flows=flows)
    return ws, _record("job_iter", text="已完成", extra={"kind": "work"})


def test_iteration_route_complete_trace_and_plan_blocks(tmp_path):
    ws, record = _iteration_fixture(tmp_path, route="complete")
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_shape(view)
    assert [flow["name"] for flow in view["flows"]] == ["project_iteration"]
    flow = view["flows"][0]
    assert flow["event_count"] == 5 and flow["planned"] is True
    assert flow["started_at"] == "2026-12-16T03:00:02.000000+00:00"
    assert flow["finished_at"] == "2026-12-16T03:00:03.400000+00:00"
    assert flow["duration_ms"] == 1400.0
    assert flow["events"][1]["event_type"] == "supervise.round_plan"
    assert flow["events"][1]["label"] == "本轮计划"
    assert flow["events"][1]["detail"]["steps"] == ["执行并核验：查看图片"]
    assert flow["events"][1]["detail"]["goal"] == "完成一次有界的本地操作：查看图片"
    assert flow["events"][1]["detail"]["flows"] == ["project_iteration"]
    assert flow["events"][2]["event_type"] == "project.plan_propose"
    assert flow["events"][2]["detail"]["plan"] == ["执行并核验：查看图片"]
    route_event = flow["events"][3]
    assert route_event["event_type"] == "core.route_next"
    assert route_event["label"] == "下一步决策"
    assert route_event["detail"]["route"] == "complete"
    assert route_event["detail"]["reason"] == "no deterministic trigger contract is fully satisfied"

    assert len(view["plan"]) == 2
    entry, route = view["plan"]
    assert entry["kind"] == "entry" and entry["title"] == "本轮计划"
    assert entry["at"] == "2026-12-16T03:00:01.000000+00:00"
    assert entry["flows"] == ["project_iteration"]
    assert entry["steps"] == ["执行并核验：查看图片"]
    assert entry["goal"] == "查看图片"
    assert entry["text"] == "本轮计划：调用 flow project_iteration；目标：查看图片"
    assert route["kind"] == "route" and route["title"] == "下一步决策"
    assert route["route"] == "complete"
    assert route["reason"] == "no deterministic trigger contract is fully satisfied"
    assert route["flows"] == [] and route["steps"] == [] and route["next_goals"] == []
    assert route["at"] == "2026-12-16T03:00:03.200000+00:00"
    # decision line only; reason/flows are structured fields (no duplicated route= in text)
    assert route["text"] == "决定：完成（complete）"
    assert "route=" not in route["text"]
    assert [item["type"] for item in view["trace"]] == ["plan", "flow", "plan"]
    assert view["trace"][0]["plan"] == entry
    assert view["trace"][2]["plan"] == route
    assert view["plan"] == [item["plan"] for item in view["trace"] if item["type"] == "plan"]


def test_iteration_route_continue_is_next_round_plan(tmp_path):
    ws, record = _iteration_fixture(tmp_path, route="continue", next_goal="继续完善方案")
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_shape(view)
    entry, route = view["plan"]
    assert entry["kind"] == "entry" and entry["steps"] == ["执行并核验：查看图片"]
    assert route["kind"] == "route"
    assert route["title"] == "下一步决策"
    assert route["route"] == "continue"
    assert route["text"] == "决定：继续（continue）"
    assert entry["text"] == "本轮计划：调用 flow project_iteration；目标：查看图片"
    assert route["flows"] == ["project_iteration"]
    assert route["next_goals"] == ["继续完善方案"]
    assert route["steps"] == ["继续完善方案"]
    assert route["goal"] == "继续完善方案"
    assert route["reason"] == "no deterministic trigger contract is fully satisfied"
    # next goal/flow are structured fields; text is only the decision line
    assert route["text"] == "决定：继续（continue）"
    assert "继续完善方案" in route["next_goals"]
    assert [item["type"] for item in view["trace"]] == ["plan", "flow", "plan"]


def test_iteration_entry_steps_fall_back_to_plan_propose(tmp_path):
    ws, record = _iteration_fixture(tmp_path, route="complete", plan_propose_only=True)
    view = bubble_view.project_bubble(record, workspace=ws)
    _assert_shape(view)
    entry = view["plan"][0]
    assert entry["steps"] == ["执行并核验：查看图片"]
    assert view["flows"][0]["events"][1]["event_type"] == "project.plan_propose"


# ---------------------------------------------------------------------------
# d) multi-flow: route + round plan between flow boxes
# ---------------------------------------------------------------------------

def test_multi_flow_trace_orders_route_and_round_blocks_between_flows(tmp_path):
    ws = tmp_path / "ws"
    job = {
        "job_id": "job_multi", "flow_id": "flow_a", "flow_type": "project_research_cycle",
        "status": "completed", "title": "多 flow", "request": "多阶段任务",
        "intent_contract": {"goal": ["多阶段任务"], "original_request": "多阶段任务"},
    }
    events = [
        {"at": "2026-12-16T04:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_multi", "message": "多阶段任务", "flow_id": "flow_a",
         "intent_contract": {"goal": ["多阶段任务"], "original_request": "多阶段任务"},
         "flow_plan": {"name": "project_research_cycle", "version": "2.0.0"}},
        {"at": "2026-12-16T04:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_multi", "flow_id": "flow_a",
         "flow_plan": {"name": "project_research_cycle", "version": "2.0.0"}},
        {"at": "2026-12-16T04:00:02.000000+00:00", "kind": "flow_plan",
         "job_id": "job_multi", "flow_id": "flow_b",
         "flow_plan": {"name": "project_cycle_round", "version": "1.1.0"}},
    ]
    events += _pair(
        flow_id="flow_a", flow_type="project_research_cycle", node_id="round_plan",
        event_id="evt_a_round", event_type="supervise.round_plan",
        start="2026-12-16T04:00:02.100000+00:00",
        finish="2026-12-16T04:00:02.200000+00:00", duration_ms=100.0,
        output={"semantic_output": {
            "goal": "阶段一目标",
            "flows": [{"flow": "project_research_cycle", "goal": "阶段一目标",
                       "acceptance": ["阶段一验收"]}]}},
    )
    events += _pair(
        flow_id="flow_a", flow_type="project_research_cycle", node_id="route",
        event_id="evt_a_route", event_type="core.route_next",
        start="2026-12-16T04:00:03.000000+00:00",
        finish="2026-12-16T04:00:03.200000+00:00", duration_ms=200.0,
        output={"semantic_output": {
            "primary_route": "continue", "reason": "需要下一轮",
            "next_event_candidates": [{"goal": "完成第二轮"}]}},
    )
    events += _pair(
        flow_id="flow_a", flow_type="project_research_cycle", node_id="send",
        event_id="evt_a_send", event_type="delivery.send_text",
        start="2026-12-16T04:00:03.300000+00:00",
        finish="2026-12-16T04:00:03.400000+00:00", duration_ms=100.0,
        output={"message": "阶段一完成", "summary": "消息已写入 Web 运行详情"},
    )
    events += _pair(
        flow_id="flow_b", flow_type="project_cycle_round", node_id="round_plan",
        event_id="evt_b_round", event_type="supervise.round_plan",
        start="2026-12-16T04:00:04.100000+00:00",
        finish="2026-12-16T04:00:04.200000+00:00", duration_ms=100.0,
        output={"semantic_output": {
            "goal": "第二轮目标",
            "flows": [{"flow": "project_cycle_round", "goal": "第二轮目标",
                       "acceptance": ["阶段二验收"]}]}},
    )
    events += _pair(
        flow_id="flow_b", flow_type="project_cycle_round", node_id="send",
        event_id="evt_b_send", event_type="delivery.send_text",
        start="2026-12-16T04:00:05.000000+00:00",
        finish="2026-12-16T04:00:05.100000+00:00", duration_ms=100.0,
        output={"message": "第二轮完成", "summary": "消息已写入 Web 运行详情"},
    )
    events += _pair(
        flow_id="flow_b", flow_type="project_cycle_round", node_id="route",
        event_id="evt_b_route", event_type="core.route_next",
        start="2026-12-16T04:00:06.000000+00:00",
        finish="2026-12-16T04:00:06.200000+00:00", duration_ms=200.0,
        output={"semantic_output": {
            "primary_route": "complete", "reason": "全部完成",
            "next_event_candidates": []}},
    )
    # A lifecycle flow mixed into a multi-flow job stays internal.
    events += _pair(
        flow_id="notify_job_multi_1", flow_type="lifecycle_notification",
        node_id="compose", event_id="evt_life", event_type="notification.lifecycle_compose",
        start="2026-12-16T04:00:00.500000+00:00",
        finish="2026-12-16T04:00:00.600000+00:00", duration_ms=10.0,
        output={"summary": "已收到"},
    )
    events.append({"at": "2026-12-16T04:00:07.000000+00:00", "kind": "job_terminal",
                   "job_id": "job_multi", "status": "completed",
                   "flow_id": "flow_a", "flow_type": "project_research_cycle"})
    flows = {
        "flow_a": _flow_file(
            "flow_a", "project_research_cycle", version="2.0.0",
            node_summaries={
                "round_plan": {"event_id": "evt_a_round", "status": "completed",
                               "headline": "阶段一规划", "outcome": "阶段一规划"},
                "route": {"event_id": "evt_a_route", "status": "completed",
                          "headline": "需要下一轮", "outcome": "需要下一轮",
                          "next_event_candidates": [{"goal": "完成第二轮"}]},
                "send": {"event_id": "evt_a_send", "status": "completed",
                         "headline": "消息已写入 Web 运行详情"},
            }),
        "flow_b": _flow_file(
            "flow_b", "project_cycle_round", version="1.1.0",
            node_summaries={
                "round_plan": {"event_id": "evt_b_round", "status": "completed",
                               "headline": "阶段二规划", "outcome": "阶段二规划"},
                "send": {"event_id": "evt_b_send", "status": "completed",
                         "headline": "消息已写入 Web 运行详情"},
                "route": {"event_id": "evt_b_route", "status": "completed",
                          "headline": "全部完成", "outcome": "全部完成"},
            }),
    }
    _write_workspace(ws, job=job, events=events, flows=flows)
    view = bubble_view.project_bubble(_record("job_multi", text="多阶段完成",
                                              extra={"kind": "work"}), workspace=ws)
    _assert_shape(view)

    assert [flow["name"] for flow in view["flows"]] == ["project_research_cycle",
                                                        "project_cycle_round"]
    assert [flow["label"] for flow in view["flows"]] == ["研究循环", "迭代轮次"]
    assert [flow["version"] for flow in view["flows"]] == ["2.0.0", "1.1.0"]
    assert [flow["event_count"] for flow in view["flows"]] == [3, 3]
    assert all(flow["planned"] for flow in view["flows"])
    assert [(flow["flow_id"], flow["status"]) for flow in view["flows"]] == [
        ("flow_a", "completed"), ("flow_b", "completed")]
    assert [flow["flow_type"] for flow in view["internal_flows"]] == ["lifecycle_notification"]
    assert view["internal_flows"][0]["event_count"] == 1

    kinds = [(item["type"], item.get("plan", {}).get("kind") if item["type"] == "plan"
              else item["flow"]["name"]) for item in view["trace"]]
    assert kinds == [
        ("plan", "entry"),
        ("flow", "project_research_cycle"),
        ("plan", "route"),
        ("plan", "round"),
        ("flow", "project_cycle_round"),
        ("plan", "route"),
    ]
    entry, route_a, round_b, route_b = view["plan"]
    assert entry["flows"] == ["project_research_cycle", "project_cycle_round"]
    assert entry["steps"] == ["阶段一验收"]
    assert entry["goal"] == "多阶段任务"
    assert route_a["title"] == "下一步决策" and route_a["route"] == "continue"
    assert route_a["text"] == "决定：继续（continue）"
    assert route_a["flows"] == ["project_cycle_round"]
    assert route_a["next_goals"] == ["完成第二轮"]
    assert route_a["at"] == "2026-12-16T04:00:03.200000+00:00"
    assert round_b["kind"] == "round" and round_b["title"] == "下一轮计划"
    assert round_b["flows"] == ["project_cycle_round"]
    assert round_b["steps"] == ["阶段二验收"]
    assert round_b["goal"] == "第二轮目标"
    assert round_b["at"] == "2026-12-16T04:00:04.200000+00:00"
    assert route_b["title"] == "下一步决策" and route_b["route"] == "complete"
    assert route_b["text"] == "决定：完成（complete）"
    assert route_b["flows"] == [] and route_b["reason"] == "全部完成"
    assert route_b["at"] == "2026-12-16T04:00:06.200000+00:00"
    assert view["plan"] == [item["plan"] for item in view["trace"] if item["type"] == "plan"]


# ---------------------------------------------------------------------------
# e) lifecycle-only / output suppressed
# ---------------------------------------------------------------------------

def test_lifecycle_only_job_is_suppressed_and_kept_internal(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_life", "flow_id": "flow_life", "flow_type": "computer_use",
           "status": "completed", "request": "hello"}
    events = [
        {"at": "2026-12-16T05:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_life", "message": "hello", "flow_id": "flow_life",
         "intent_contract": {"goal": ["hello"], "original_request": "hello"},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T05:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_life", "flow_id": "flow_life",
         "flow_plan": {"name": "computer_use", "version": "1.0.0"}},
    ]
    events += _pair(
        flow_id="notify_job_life_1", flow_type="lifecycle_notification", node_id="compose",
        event_id="evt_l1", event_type="notification.lifecycle_compose",
        start="2026-12-16T05:00:01.100000+00:00",
        finish="2026-12-16T05:00:01.200000+00:00", duration_ms=10.0,
        output={"summary": "已收到"},
    )
    events += _pair(
        flow_id="notify_job_life_1", flow_type="lifecycle_notification", node_id="send",
        event_id="evt_l2", event_type="delivery.send_text",
        start="2026-12-16T05:00:01.200000+00:00",
        finish="2026-12-16T05:00:01.300000+00:00", duration_ms=10.0,
        output={"summary": "消息已写入 Web 运行详情"},
    )
    flows = {"flow_life": _flow_file(
        "flow_life", "computer_use", version="1.0.0",
        node_summaries={"computer_use": {"event_id": "evt_missing", "status": "completed",
                                        "headline": "不应出现", "outcome": "不应出现"}})}
    _write_workspace(ws, job=job, events=events, flows=flows)
    view = bubble_view.project_bubble(_record("job_life", text="已收到", extra={"kind": "chat"}),
                                     workspace=ws)
    _assert_shape(view)
    assert view["flows"] == [] and view["plan"] == [] and view["trace"] == []
    assert len(view["internal_flows"]) == 1
    internal = view["internal_flows"][0]
    assert internal["flow_id"] == "notify_job_life_1"
    assert internal["flow_type"] == "lifecycle_notification"
    assert internal["event_count"] == 2
    assert [event["label"] for event in internal["events"]] == ["回执生成", "发送"]
    assert internal["user_visible"] is False
    # Lifecycle events never leak into the rendered trace or plan.
    dumped = json.dumps(view["trace"], ensure_ascii=False)
    assert "notify_job_life_1" not in dumped and "lifecycle_notification" not in dumped
    assert "不应出现" not in json.dumps(view["trace"], ensure_ascii=False)


# ---------------------------------------------------------------------------
# f) legacy fallback: steps-only, CUA-only, mixed, neither
# ---------------------------------------------------------------------------

def test_legacy_steps_only_synthesizes_flow_events_and_keeps_legacy_fields():
    record = _record("job_old", text="工作已完成", extra={
        "kind": "work", "elapsed_seconds": 12.5,
        "steps": [
            {"ts": "2026-12-10T01:00:00+00:00", "label": "计划", "detail": "第一步\n第二行",
             "status": "ok", "event_id": "e1"},
            {"ts": "2026-12-10T01:00:05+00:00", "label": "执行", "detail": "完成",
             "status": "done"},
        ],
    })
    view = bubble_view.project_bubble(record)
    _assert_shape(view)
    assert view["flow_type"] == "iteration"
    assert [step["label"] for step in view["steps"]] == ["计划", "执行"]  # legacy unchanged
    assert view["plan"] == []
    assert len(view["flows"]) == 1
    flow = view["flows"][0]
    assert flow["flow_id"] == "legacy" and flow["name"] == "iteration"
    assert flow["flow_type"] == "iteration" and flow["label"] == "历史记录"
    assert flow["status"] == "done" and flow["planned"] is False
    assert flow["version"] == "" and flow["event_count"] == 2
    assert flow["duration_ms"] == 12500.0
    assert flow["started_at"] == "2026-12-10T01:00:00+00:00"
    assert flow["finished_at"] == "2026-12-10T01:00:05+00:00"
    first, second = flow["events"]
    assert first["event_id"] == "e1"
    assert first["event_type"] == "legacy.step" and first["label"] == "计划"
    assert first["status"] == "ok" and first["started_at"] == "2026-12-10T01:00:00+00:00"
    assert first["finished_at"] == "" and first["duration_ms"] is None
    assert first["attempt"] == 1
    assert first["summary"] == "第一步"
    assert first["detail"]["text"] == "第一步\n第二行"
    assert first["error"] == ""
    assert second["event_id"] == "step-2"
    assert second["label"] == "执行" and second["status"] == "done"
    assert second["summary"] == "完成"
    assert view["trace"] == [{"type": "flow", "flow": flow}]
    assert view["internal_flows"] == []


def test_legacy_cua_only_synthesizes_computer_use_run_event():
    actions = [
        {"action_id": "a1", "app": "notepad", "action": "type", "status": "done",
         "result": "typed", "created_at": 1797315318.0, "finished_at": 1797315320.0,
         "elapsed_ms": 2000, "screenshot_sha256": "sha1"},
        {"action_id": "a2", "app": "desktop", "action": "screenshot", "status": "done",
         "result": "shot", "created_at": 1797315321.0, "finished_at": 1797315322.0,
         "elapsed_ms": 1000},
    ]
    record = _record("job_cua_old", text="我看到了屏幕", extra={
        "kind": "chat", "flow_type": "computer_use", "elapsed_seconds": 5.0,
        "cua": {"session_id": "cua:msg_old", "actions": actions},
    })
    view = bubble_view.project_bubble(record)
    _assert_shape(view)
    assert view["steps"] == []
    assert view["plan"] == []
    assert len(view["flows"]) == 1
    flow = view["flows"][0]
    assert flow["flow_id"] == "computer_use" and flow["name"] == "computer_use"
    assert flow["flow_type"] == "computer_use" and flow["label"] == "电脑操作"
    assert flow["status"] == "done" and flow["planned"] is False
    assert flow["event_count"] == 1
    assert flow["duration_ms"] == 5000.0
    assert flow["started_at"] == datetime.fromtimestamp(1797315318, tz=timezone.utc).isoformat()
    run = flow["events"][0]
    assert run["event_id"] == "cua:legacy"
    assert run["event_type"] == "computer_use.run" and run["label"] == "执行电脑操作"
    assert run["status"] == "done" and run["attempt"] == 1
    assert run["summary"] == "2 条电脑操作"
    assert [action["action_id"] for action in run["detail"]["actions"]] == ["a1", "a2"]
    assert run["detail"]["actions"][0]["screenshot_url"].startswith(
        "/api/cua/actions/a1/screenshot")
    assert run["detail"]["actions"][0]["params_summary"] is None  # canonical missing key
    assert run["detail"]["cua_session_id"] == "cua:msg_old"
    assert view["trace"] == [{"type": "flow", "flow": flow}]
    # legacy cua stays intact
    assert [action["action_id"] for action in view["cua"]["actions"]] == ["a1", "a2"]


def test_legacy_steps_plus_cua_adds_only_unattached_action_event():
    step_cua = {"action_id": "s1", "app": "notepad", "action": "type", "status": "done",
                "result": "typed"}
    other = {"action_id": "s2", "app": "desktop", "action": "screenshot", "status": "done",
             "result": "shot"}
    record = _record("job_mix", text="完成", extra={
        "kind": "work", "cua": {"session_id": "cua:mix", "actions": [step_cua, other]},
        "steps": [
            {"ts": "2026-12-10T02:00:00+00:00", "label": "执行", "detail": "点了一下",
             "status": "ok", "cua": step_cua},
        ],
    })
    view = bubble_view.project_bubble(record)
    _assert_shape(view)
    flow = view["flows"][0]
    assert flow["flow_id"] == "legacy" and flow["label"] == "历史记录"
    assert flow["flow_type"] == "computer_use" and flow["name"] == "computer_use"
    assert flow["event_count"] == 2
    assert flow["events"][0]["event_id"] == "step-1"
    assert flow["events"][0]["detail"]["actions"][0]["action_id"] == "s1"
    run = flow["events"][1]
    assert run["event_type"] == "computer_use.run"
    assert [action["action_id"] for action in run["detail"]["actions"]] == ["s2"]
    assert run["detail"]["cua_session_id"] == "cua:mix"


def test_neither_steps_nor_cua_projects_empty_trace():
    view = bubble_view.project_bubble(_record("job_plain", text="直接回答", extra={"kind": "chat"}))
    _assert_shape(view)
    assert view["flows"] == [] and view["plan"] == [] and view["trace"] == []
    assert view["internal_flows"] == []
    assert view["final_text"] == "直接回答"


def test_legacy_unknown_event_type_falls_back_to_raw_label():
    record = _record("job_unknown_legacy", extra={
        "kind": "work",
        "steps": [{"ts": "t1", "detail": "did it", "status": "ok", "event_type": "custom.mystery"}],
    })
    view = bubble_view.project_bubble(record)
    _assert_shape(view)
    event = view["flows"][0]["events"][0]
    assert event["event_type"] == "custom.mystery"
    assert event["label"] == "custom.mystery"
    assert event["summary"] == "did it"


# ---------------------------------------------------------------------------
# g) unknown labels, missing flow file, running/failed, JSON safety
# ---------------------------------------------------------------------------

def test_unknown_event_type_label_and_missing_flow_file_fallback(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_edge", "flow_id": "flow_missing", "flow_type": "custom_flow",
           "status": "running", "request": "edge"}
    events = [
        {"at": "2026-12-16T06:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_edge", "message": "edge", "flow_id": "flow_missing",
         "intent_contract": {"goal": ["edge"], "original_request": "edge"},
         "flow_plan": {"name": "custom_flow", "version": "0.1"}},
        {"at": "2026-12-16T06:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_edge", "flow_id": "flow_missing",
         "flow_plan": {"name": "custom_flow", "version": "0.1"}},
        _row("2026-12-16T06:00:02.000000+00:00", "started", flow_id="flow_missing",
             flow_type="custom_flow", node_id="n1", event_id="evt_run",
             event_type="custom.mystery", status="running"),
        _row("2026-12-16T06:00:03.000000+00:00", "started", flow_id="flow_missing",
             flow_type="custom_flow", node_id="n2", event_id="evt_done",
             event_type="custom.other", status="running"),
        _row("2026-12-16T06:00:03.400000+00:00", "finished", flow_id="flow_missing",
             flow_type="custom_flow", node_id="n2", event_id="evt_done",
             event_type="custom.other", status="completed", duration_ms=400.0,
             output={"summary": "other done"}),
    ]
    _write_workspace(ws, job=job, events=events)  # no flow file
    view = bubble_view.project_bubble(_record("job_edge", text="处理中",
                                              extra={"kind": "work"}, status="running"),
                                     workspace=ws)
    _assert_shape(view)
    assert view["flow_type"] == "iteration"  # unknown flow_type maps to iteration bucket
    assert view["plan"][0]["flows"] == ["custom_flow"]
    assert view["plan"][0]["steps"] == []
    flow = view["flows"][0]
    assert flow["flow_id"] == "flow_missing" and flow["name"] == "custom_flow"
    assert flow["flow_type"] == "custom_flow" and flow["label"] == "custom_flow"
    assert flow["version"] == "0.1" and flow["planned"] is True
    assert flow["status"] == "running"
    assert flow["started_at"] == "2026-12-16T06:00:02.000000+00:00"
    assert flow["finished_at"] == ""
    assert flow["duration_ms"] is None
    running, done = flow["events"]
    assert running["event_type"] == "custom.mystery"
    assert running["label"] == "custom.mystery"
    assert running["status"] == "running"
    assert running["finished_at"] == "" and running["duration_ms"] is None
    assert running["summary"] == ""
    assert done["label"] == "custom.other" and done["status"] == "completed"
    assert done["duration_ms"] == 400.0 and done["summary"] == "other done"


def test_failed_event_sets_error_top_level_and_detail(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_fail", "flow_id": "flow_fail", "flow_type": "project_iteration",
           "status": "failed", "request": "fail", "error": "job failed"}
    events = [
        {"at": "2026-12-16T07:00:00.000000+00:00", "kind": "run_intake",
         "job_id": "job_fail", "message": "fail", "flow_id": "flow_fail",
         "intent_contract": {"goal": ["fail"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T07:00:01.000000+00:00", "kind": "flow_plan",
         "job_id": "job_fail", "flow_id": "flow_fail",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    events += _pair(
        flow_id="flow_fail", flow_type="project_iteration", node_id="execute",
        event_id="evt_fail", event_type="project.action_execute",
        start="2026-12-16T07:00:02.000000+00:00",
        finish="2026-12-16T07:00:02.500000+00:00", duration_ms=500.0,
        status="failed", output={"error": "boom", "status": "failed"},
    )
    events.append({"at": "2026-12-16T07:00:03.000000+00:00", "kind": "job_terminal",
                   "job_id": "job_fail", "status": "failed", "flow_id": "flow_fail",
                   "flow_type": "project_iteration", "error": "boom"})
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_fail", text="失败",
                                              extra={"kind": "work"}, status="error"),
                                     workspace=ws)
    _assert_shape(view)
    assert view["status"] == "error"
    flow = view["flows"][0]
    assert flow["status"] == "failed"
    event = flow["events"][0]
    assert event["status"] == "failed"
    assert event["error"] == "boom"
    assert event["detail"]["error"] == "boom"
    assert event["detail"]["summary"] == "boom"


def test_inline_run_log_handles_datetime_nan_huge_and_secret_values():
    when = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"at": "2026-12-16T08:00:00+00:00", "kind": "run_intake", "job_id": "job_inline",
         "message": "inline", "flow_id": "flow_inline",
         "intent_contract": {"goal": ["inline"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T08:00:01+00:00", "kind": "flow_plan", "job_id": "job_inline",
         "flow_id": "flow_inline",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        _row("2026-12-16T08:00:02+00:00", "started", flow_id="flow_inline",
             flow_type="project_iteration", node_id="plan",
             event_id="evt_i", event_type="project.plan_propose", status="running"),
        _row("2026-12-16T08:00:02.200000+00:00", "finished", flow_id="flow_inline",
             flow_type="project_iteration", node_id="plan",
             event_id="evt_i", event_type="project.plan_propose", status="completed",
             duration_ms=200.0,
             output={"when": when, "value": float("nan"), "inf": float("inf"),
                     "huge": "z" * 10000, "secret": "do-not-leak",
                     "api_key": "do-not-leak", "summary": "inline summary",
                     "semantic_output": {"selected": {
                         "description": "inline plan",
                         "parameters": {"plan_steps": ["inline step"]}}}}),
    ]
    record = _record("job_inline", text="inline done", extra={"kind": "work"})
    view = bubble_view.project_bubble(record, job={"job_id": "job_inline", "run_log": rows})
    _assert_shape(view)
    assert view["plan"][0]["steps"] == ["inline step"]
    flow = view["flows"][0]
    assert flow["flow_id"] == "flow_inline"
    assert flow["status"] == "completed" and flow["duration_ms"] == 200.0
    event = flow["events"][0]
    assert event["event_type"] == "project.plan_propose"
    assert event["detail"]["plan"] == ["inline step"]
    assert event["detail"]["summary"] == "inline summary"
    assert "when" in event["detail"]["output_excerpt"]
    assert "2026-12-16T08:00:00" in event["detail"]["output_excerpt"]
    assert len(event["detail"]["output_excerpt"]) <= 2000
    encoded = json.dumps(view, ensure_ascii=False, allow_nan=False)
    assert "do-not-leak" not in encoded
    assert "NaN" not in encoded and "Infinity" not in encoded
    assert "z" * 3000 not in encoded


def test_event_time_and_status_csv_like_payload_is_bounded(tmp_path):
    """Long raw output is capped and still JSON-safe."""
    ws = tmp_path / "ws"
    job = {"job_id": "job_big", "flow_id": "flow_big", "flow_type": "project_iteration",
           "status": "completed"}
    events = [
        {"at": "2026-12-16T09:00:00+00:00", "kind": "run_intake", "job_id": "job_big",
         "message": "big", "flow_id": "flow_big",
         "intent_contract": {"goal": ["big"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T09:00:01+00:00", "kind": "flow_plan", "job_id": "job_big",
         "flow_id": "flow_big",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        _row("2026-12-16T09:00:02+00:00", "started", flow_id="flow_big",
             flow_type="project_iteration", node_id="execute",
             event_id="evt_big", event_type="project.action_execute", status="running"),
        _row("2026-12-16T09:00:02.100000+00:00", "finished", flow_id="flow_big",
             flow_type="project_iteration", node_id="execute",
             event_id="evt_big", event_type="project.action_execute", status="completed",
             duration_ms=100.0,
             output={"summary": "done", "stdout": "q" * 9000,
                     "items": list(range(500)), "nested": {"k": "v" * 3000}}),
    ]
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_big", text="done", extra={"kind": "work"}),
                                     workspace=ws)
    _assert_shape(view)
    event = view["flows"][0]["events"][0]
    assert len(event["detail"]["output_excerpt"]) <= 2000
    assert event["detail"]["output_excerpt"].count("q") < 2000
    assert "q" * 4000 not in json.dumps(view)


# ---------------------------------------------------------------------------
# h) real workspace read-only projection
# ---------------------------------------------------------------------------

def _real_workspace_or_skip() -> Path:
    ws = REAL_WORKSPACE
    if not (ws / "conversations").is_dir() or not (ws / "state" / "event_flows").is_dir():
        pytest.skip(f"real workspace not available at {ws}")
    return ws


def _real_message(ws: Path, conv_id: str, job_id: str):
    candidates = [ws / "conversations" / f"{conv_id}.json"]
    if conv_id.startswith("conv_"):
        candidates += sorted((ws / "conversations").glob(f"{conv_id[:12]}*.json"))
    for path in candidates:
        if not path.is_file():
            continue
        conversation = json.loads(path.read_text(encoding="utf-8"))
        for message in conversation.get("messages") or []:
            if (message.get("role") == "assistant"
                    and ((message.get("extra") or {}).get("job_id") == job_id
                         or not job_id)):
                return conversation.get("conversation_id") or conv_id, message
    for path in sorted((ws / "conversations").glob("*.json")):
        try:
            conversation = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for message in conversation.get("messages") or []:
            if (message.get("role") == "assistant"
                    and (message.get("extra") or {}).get("job_id") == job_id):
                return conversation.get("conversation_id") or path.stem, message
    pytest.skip(f"real conversation for {job_id} not found")


def test_real_workspace_direct_cua_iteration_read_only():
    ws = _real_workspace_or_skip()
    if not (ws / "state" / "run_logs").is_dir():
        pytest.skip("real run_logs not available")

    conv_id, message = _real_message(ws, "conv_a7c56042e84e", "job_e21388c49f614259")
    direct = bubble_view.project_bubble(message, workspace=ws)
    _assert_shape(direct)
    assert [flow["name"] for flow in direct["flows"]] == ["direct_answer"]
    flow = direct["flows"][0]
    assert flow["event_count"] == 3
    assert _events(flow) == ["interaction.entry_reply", "delivery.send_text", "delivery.verify"]
    assert [event["label"] for event in flow["events"]] == ["生成回复", "发送", "送达确认"]
    assert [event["status"] for event in flow["events"]] == ["completed"] * 3
    assert all(isinstance(event["duration_ms"], float) for event in flow["events"])
    assert flow["planned"] is True and flow["status"] == "completed"
    assert direct["plan"][0]["kind"] == "entry"
    assert direct["plan"][0]["flows"] == ["direct_answer"]
    assert direct["plan"][0]["steps"] == []
    assert [item["type"] for item in direct["trace"]] == ["plan", "flow"]
    assert all(item["flow"]["flow_type"] != "lifecycle_notification"
               for item in direct["trace"] if item["type"] == "flow")
    assert [internal["flow_type"] for internal in direct["internal_flows"]] == [
        "lifecycle_notification"]

    conv_id, message = _real_message(ws, "conv_ff992cdd02ed", "job_ca4a4dc7364c4067")
    cua = bubble_view.project_bubble(message, workspace=ws)
    _assert_shape(cua)
    assert [flow["name"] for flow in cua["flows"]] == ["computer_use"]
    flow = cua["flows"][0]
    assert flow["event_count"] == 7
    assert _events(flow) == [
        "computer_use.prepare", "computer_use.plan", "computer_use.run",
        "computer_use.verify", "computer_use.compose", "delivery.send_text",
        "delivery.verify",
    ]
    run = flow["events"][2]
    assert run["status"] == "completed"
    actions = run["detail"]["actions"]
    assert len(actions) == 11
    assert all("params_summary" in action and "result" in action for action in actions)
    assert run["detail"]["cua_session_id"].startswith("cua:")
    assert [event["event_type"] for event in flow["events"]].count("computer_use.run") == 1
    assert all(not event["detail"].get("actions")
               for event in flow["events"] if event["event_type"] != "computer_use.run")
    assert cua["plan"][0]["flows"] == ["computer_use"]
    assert [item["type"] for item in cua["trace"]] == ["plan", "flow"]
    assert [internal["flow_type"] for internal in cua["internal_flows"]] == [
        "lifecycle_notification"]
    # legacy CUA fields preserved
    assert len(cua["cua"]["actions"]) == 11 and cua["steps"]

    conv_id, message = _real_message(ws, "conv_4925694e5f66", "job_1bf44dc7a413494b")
    iteration = bubble_view.project_bubble(message, workspace=ws)
    _assert_shape(iteration)
    assert [flow["name"] for flow in iteration["flows"]] == ["project_iteration"]
    flow = iteration["flows"][0]
    assert flow["event_count"] >= 28
    assert flow["event_count"] == len(flow["events"])
    assert flow["status"] == "completed" and flow["planned"] is True
    assert flow["label"] == "项目迭代" and flow["version"] == "3.5.0"
    kinds = [item["type"] for item in iteration["trace"]]
    assert kinds == ["plan", "flow", "plan"]
    entry, route = iteration["plan"]
    assert entry["kind"] == "entry" and entry["title"] == "本轮计划"
    assert entry["flows"] == ["project_iteration"]
    assert entry["steps"] == ["执行并核验：请查看我上传的图片。"]
    assert entry["goal"] == "请查看我上传的图片。"
    assert route["kind"] == "route" and route["title"] == "下一步决策"
    assert route["route"] == "complete" and route["flows"] == []
    assert route["reason"] == "no deterministic trigger contract is fully satisfied"
    assert route["at"] == "2026-12-15T06:16:58.799489+00:00"
    assert iteration["plan"] == [item["plan"] for item in iteration["trace"]
                                if item["type"] == "plan"]
    round_events = [event for event in flow["events"]
                    if event["event_type"] == "supervise.round_plan"]
    assert len(round_events) == 1
    assert round_events[0]["label"] == "本轮计划"
    assert round_events[0]["detail"]["steps"] == ["执行并核验：请查看我上传的图片。"]
    route_events = [event for event in flow["events"]
                    if event["event_type"] == "core.route_next"]
    assert len(route_events) == 1
    assert route_events[0]["detail"]["route"] == "complete"
    assert route_events[0]["detail"]["reason"] == route["reason"]
    assert [internal["flow_type"] for internal in iteration["internal_flows"]] == [
        "lifecycle_notification"]
    # No event row leaks a private path into the bounded excerpt.
    assert all(len(event["detail"].get("output_excerpt", "")) <= 2000
               for event in flow["events"])


# ---------------------------------------------------------------------------
# Additional edge coverage: retries, notify-only, waiting route, queued plans
# ---------------------------------------------------------------------------

def test_retry_attempts_for_same_event_id_use_latest_attempt(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_retry", "flow_id": "flow_retry", "flow_type": "project_iteration",
           "status": "completed"}
    events = [
        {"at": "2026-12-16T10:00:00+00:00", "kind": "run_intake", "job_id": "job_retry",
         "message": "retry", "flow_id": "flow_retry",
         "intent_contract": {"goal": ["retry"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T10:00:01+00:00", "kind": "flow_plan", "job_id": "job_retry",
         "flow_id": "flow_retry",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        _row("2026-12-16T10:00:02+00:00", "started", flow_id="flow_retry",
             flow_type="project_iteration", node_id="execute", event_id="evt_retry",
             event_type="project.action_execute", status="running", attempt=1),
        _row("2026-12-16T10:00:03+00:00", "finished", flow_id="flow_retry",
             flow_type="project_iteration", node_id="execute", event_id="evt_retry",
             event_type="project.action_execute", status="failed", attempt=1,
             duration_ms=1000.0, output={"error": "first try failed"}),
        _row("2026-12-16T10:00:04+00:00", "started", flow_id="flow_retry",
             flow_type="project_iteration", node_id="execute", event_id="evt_retry",
             event_type="project.action_execute", status="running", attempt=2),
        _row("2026-12-16T10:00:04.050000+00:00", "finished", flow_id="flow_retry",
             flow_type="project_iteration", node_id="execute", event_id="evt_retry",
             event_type="project.action_execute", status="completed", attempt=2,
             duration_ms=50.0, output={"summary": "second try worked"}),
    ]
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_retry", text="完成", extra={"kind": "work"}),
                                     workspace=ws)
    _assert_shape(view)
    flow = view["flows"][0]
    assert flow["event_count"] == 1
    event = flow["events"][0]
    assert event["event_id"] == "evt_retry"
    assert event["attempt"] == 2
    assert event["status"] == "completed"
    assert event["started_at"] == "2026-12-16T10:00:04+00:00"
    assert event["finished_at"] == "2026-12-16T10:00:04.050000+00:00"
    assert event["duration_ms"] == 50.0
    assert event["summary"] == "second try worked"
    assert event["error"] == ""
    assert flow["status"] == "completed"
    assert flow["started_at"] == "2026-12-16T10:00:04+00:00"
    assert flow["duration_ms"] == 50.0


def test_notify_job_flow_without_flow_type_is_suppressed(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_notify_only", "status": "completed"}
    events = [
        {"at": "2026-12-16T11:00:00+00:00", "kind": "run_intake",
         "job_id": "job_notify_only", "message": "hi", "flow_id": "flow_never",
         "intent_contract": {"goal": ["hi"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    events += _pair(
        flow_id="notify_job_notify_only_1", flow_type="", node_id="compose",
        event_id="evt_n1", event_type="notification.lifecycle_compose",
        start="2026-12-16T11:00:01+00:00", finish="2026-12-16T11:00:01.100000+00:00",
        duration_ms=100.0, output={"summary": "已收到"},
    )
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_notify_only", text="已收到",
                                              extra={"kind": "chat"}), workspace=ws)
    _assert_shape(view)
    assert view["flows"] == [] and view["plan"] == [] and view["trace"] == []
    assert len(view["internal_flows"]) == 1
    internal = view["internal_flows"][0]
    assert internal["flow_id"] == "notify_job_notify_only_1"
    assert internal["flow_type"] == "lifecycle_notification"
    assert internal["name"] == "lifecycle_notification"
    assert internal["label"] == "生命周期通知"
    assert internal["user_visible"] is False
    assert internal["event_count"] == 1


def test_route_waiting_uses_next_decision_title_time_and_reason(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_wait", "flow_id": "flow_wait", "flow_type": "project_iteration",
           "status": "completed"}
    events = [
        {"at": "2026-12-16T12:00:00+00:00", "kind": "run_intake", "job_id": "job_wait",
         "message": "wait", "flow_id": "flow_wait",
         "intent_contract": {"goal": ["wait"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T12:00:01+00:00", "kind": "flow_plan", "job_id": "job_wait",
         "flow_id": "flow_wait",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    events += _pair(
        flow_id="flow_wait", flow_type="project_iteration", node_id="route",
        event_id="evt_route", event_type="core.route_next",
        start="2026-12-16T12:00:02+00:00", finish="2026-12-16T12:00:02.500000+00:00",
        duration_ms=500.0,
        output={"semantic_output": {"primary_route": "waiting",
                                    "reason": "waiting for user reply",
                                    "next_event_candidates": [{"goal": "等待用户确认"}]}},
    )
    events += _pair(
        flow_id="flow_wait", flow_type="project_iteration", node_id="send",
        event_id="evt_send", event_type="delivery.send_text",
        start="2026-12-16T12:00:03+00:00", finish="2026-12-16T12:00:03.100000+00:00",
        duration_ms=100.0, output={"message": "等待中", "summary": "消息已写入 Web 运行详情"},
    )
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_wait", text="等待中",
                                              extra={"kind": "work"}), workspace=ws)
    _assert_shape(view)
    entry, route = view["plan"]
    assert entry["kind"] == "entry"
    assert route["kind"] == "route" and route["title"] == "下一步决策"
    assert route["route"] == "waiting"
    assert route["flows"] == []
    assert route["reason"] == "waiting for user reply"
    assert route["next_goals"] == ["等待用户确认"]
    assert route["steps"] == ["等待用户确认"]
    assert route["goal"] == "等待用户确认"
    assert route["at"] == "2026-12-16T12:00:02.500000+00:00"
    assert route["text"] == "决定：waiting"
    assert [item["type"] for item in view["trace"]] == ["plan", "flow", "plan"]


def test_selected_route_fallback_without_route_event(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_sel", "flow_id": "flow_sel", "flow_type": "project_iteration",
           "status": "completed"}
    events = [
        {"at": "2026-12-16T13:00:00+00:00", "kind": "run_intake", "job_id": "job_sel",
         "message": "sel", "flow_id": "flow_sel",
         "intent_contract": {"goal": ["sel"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T13:00:01+00:00", "kind": "flow_plan", "job_id": "job_sel",
         "flow_id": "flow_sel",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    events += _pair(
        flow_id="flow_sel", flow_type="project_iteration", node_id="send",
        event_id="evt_send", event_type="delivery.send_text",
        start="2026-12-16T13:00:02+00:00", finish="2026-12-16T13:00:02.200000+00:00",
        duration_ms=200.0, output={"message": "ok", "summary": "消息已写入 Web 运行详情"},
    )
    flows = {"flow_sel": _flow_file(
        "flow_sel", "project_iteration", version="3.5.0", selected_route="continue",
        node_summaries={"send": {"event_id": "evt_send", "status": "completed",
                                 "headline": "消息已写入 Web 运行详情"}})}
    _write_workspace(ws, job=job, events=events, flows=flows)
    view = bubble_view.project_bubble(_record("job_sel", text="ok", extra={"kind": "work"}),
                                     workspace=ws)
    _assert_shape(view)
    entry, route = view["plan"]
    assert entry["kind"] == "entry"
    assert route["kind"] == "route" and route["title"] == "下一步决策"
    assert route["route"] == "continue" and route["flows"] == ["project_iteration"]
    assert route["reason"] == "" and route["next_goals"] == [] and route["steps"] == []
    assert route["at"] == "2026-12-16T13:00:02.200000+00:00"
    assert route["text"] == "决定：继续（continue）"


def test_flow_files_discovered_by_job_id_when_run_log_absent(tmp_path):
    ws = tmp_path / "ws"
    # No run_log file at all; only a flow file whose task_id is the job.
    _write_json(ws / "state" / "application" / "jobs" / "job_disc.json", {
        "job_id": "job_disc", "status": "completed", "flow_type": "project_iteration",
    })
    _write_json(ws / "state" / "event_flows" / "flow_disc.json", {
        "flow_id": "flow_disc", "flow_type": "project_iteration", "status": "completed",
        "definition_version": "3.5.0", "task_id": "job_disc",
        "created_at": "2026-12-16T14:00:00+00:00",
        "updated_at": "2026-12-16T14:00:10+00:00",
        "completed_node_ids": ["plan", "send"],
        "node_summaries": {
            "plan": {"event_id": "evt_p", "status": "completed",
                     "headline": "已规划", "outcome": "已规划",
                     "started_at": "2026-12-16T14:00:01+00:00",
                     "finished_at": "2026-12-16T14:00:02+00:00", "duration_ms": 1000.0},
            "send": {"event_id": "evt_s", "status": "completed",
                     "headline": "已发送", "outcome": "已发送",
                     "started_at": "2026-12-16T14:00:03+00:00",
                     "finished_at": "2026-12-16T14:00:04+00:00", "duration_ms": 1000.0},
        },
        "node_outputs": {},
    })
    view = bubble_view.project_bubble(_record("job_disc", text="完成", extra={"kind": "work"}),
                                     workspace=ws)
    _assert_shape(view)
    assert len(view["flows"]) == 1
    flow = view["flows"][0]
    assert flow["flow_id"] == "flow_disc" and flow["name"] == "project_iteration"
    assert flow["flow_type"] == "project_iteration" and flow["label"] == "项目迭代"
    assert flow["version"] == "3.5.0" and flow["status"] == "completed"
    assert flow["planned"] is True
    assert flow["started_at"] == "2026-12-16T14:00:01+00:00"
    assert flow["finished_at"] == "2026-12-16T14:00:04+00:00"
    assert flow["duration_ms"] == 3000.0
    assert flow["event_count"] == 2
    assert [event["node_id"] for event in flow["events"]] == ["plan", "send"]
    assert [event["summary"] for event in flow["events"]] == ["已规划", "已发送"]
    assert view["plan"] == []
    assert [item["type"] for item in view["trace"]] == ["flow"]


def test_queued_job_with_plan_only_renders_entry_plan_and_empty_flow_box(tmp_path):
    ws = tmp_path / "ws"
    job = {"job_id": "job_q", "flow_id": "flow_q", "flow_type": "project_iteration",
           "status": "running", "request": "排队任务"}
    events = [
        {"at": "2026-12-16T15:00:00+00:00", "kind": "run_intake", "job_id": "job_q",
         "message": "排队任务", "flow_id": "flow_q",
         "intent_contract": {"goal": ["排队任务"], "precomputed_plan": ["第一步", "第二步"]},
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
        {"at": "2026-12-16T15:00:01+00:00", "kind": "flow_plan", "job_id": "job_q",
         "flow_id": "flow_q",
         "flow_plan": {"name": "project_iteration", "version": "3.5.0"}},
    ]
    _write_workspace(ws, job=job, events=events)
    view = bubble_view.project_bubble(_record("job_q", text="排队中", status="running",
                                              extra={"kind": "work"}), workspace=ws)
    _assert_shape(view)
    assert len(view["plan"]) == 1
    entry = view["plan"][0]
    assert entry["kind"] == "entry" and entry["flows"] == ["project_iteration"]
    assert entry["steps"] == ["第一步", "第二步"]
    assert entry["goal"] == "排队任务"
    assert entry["text"] == "本轮计划：调用 flow project_iteration；目标：排队任务"
    assert len(view["flows"]) == 1
    flow = view["flows"][0]
    assert flow["flow_id"] == "flow_q" and flow["name"] == "project_iteration"
    assert flow["status"] == "running" and flow["planned"] is True
    assert flow["event_count"] == 0 and flow["events"] == []
    assert flow["started_at"] == "2026-12-16T15:00:01+00:00"
    assert flow["finished_at"] == ""
    assert [item["type"] for item in view["trace"]] == ["plan", "flow"]
