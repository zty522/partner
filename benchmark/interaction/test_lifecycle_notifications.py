from types import SimpleNamespace

from partner.event_fabric import EventLedger
from partner.events.emit_progress import lifecycle_compose
from partner.runtime.lifecycle_notifications import publish_lifecycle


def _ctx(root):
    return SimpleNamespace(
        workspace=str(root), instance_id="02", project_id="molecular_generation",
        job_id="job_lifecycle", channel="web", sender_id="web-user",
        intake_instance_id="02", adapter=None,
    )


def test_lifecycle_update_is_three_events_and_unique_delivery(tmp_path):
    first=publish_lifecycle(
        workspace=tmp_path, ctx=_ctx(tmp_path), lifecycle_phase="event_started",
        flow_name="project_iteration", node_id="execute",
        event_description="执行冻结候选实验", event_index=4, event_total=8)
    second=publish_lifecycle(
        workspace=tmp_path, ctx=_ctx(tmp_path), lifecycle_phase="event_completed",
        flow_name="project_iteration", node_id="execute",
        event_description="执行冻结候选实验", event_index=4, event_total=8,
        event_summary="候选实验已产生可核验结果")
    assert first["ok"] and second["ok"]
    # The web workbench is a pull channel: each delivery is projected into the
    # job's own run trace instead of being queued for an external transport.
    for result in (first, second):
        delivery = result["delivery"]
        assert delivery["web_visible"] is True
        assert [row["channel"] for row in delivery["channel_receipts"]] == ["web"]
    assert not (tmp_path / "state/application/outbound").exists()
    summaries=EventLedger(tmp_path).recent_summaries(limit=20,include_audit=True)
    types=[row.get("event_type") for row in summaries]
    assert types.count("notification.lifecycle_compose")==2
    assert types.count("notification.lifecycle_critic")==2
    assert types.count("delivery.send_text")==2


def test_flow_plan_message_contains_actual_event_sequence(tmp_path):
    result=publish_lifecycle(
        workspace=tmp_path, ctx=_ctx(tmp_path), lifecycle_phase="flow_planned",
        flow_name="project_cycle", planned_events=["读取状态", "执行实验", "核验结果"])
    assert result["ok"]
    assert "读取状态" in result["message"]
    assert "执行实验" in result["message"]
    assert "3 个 Event" in result["message"]


def test_standard_mode_sends_milestones_but_suppresses_event_chatter(tmp_path):
    contract={"execution_constraints":{"notification_mode":"standard"}}
    quiet=publish_lifecycle(
        workspace=tmp_path,ctx=_ctx(tmp_path),lifecycle_phase="event_started",
        flow_name="project_cycle",node_id="inspect",intent_contract=contract)
    ordinary=publish_lifecycle(
        workspace=tmp_path,ctx=_ctx(tmp_path),lifecycle_phase="event_completed",
        flow_name="project_cycle",node_id="inspect",intent_contract=contract)
    milestone=publish_lifecycle(
        workspace=tmp_path,ctx=_ctx(tmp_path),lifecycle_phase="event_completed",
        flow_name="project_cycle",node_id="assess",intent_contract=contract,
        event_description="评估两轮结果",event_summary="候选优于基线",
        next_event_description="生成结果报告")
    assert quiet["suppressed"] and ordinary["suppressed"]
    assert milestone["ok"] and "候选优于基线" in milestone["message"]
    assert "下一步：生成结果报告" in milestone["message"]
    assert milestone["delivery"]["web_visible"] is True
    assert [row["channel"] for row in milestone["delivery"]["channel_receipts"]] == ["web"]


def test_standard_mode_collapses_child_flow_start_but_keeps_completion(tmp_path):
    contract={"execution_constraints":{"notification_mode":"standard"}}
    start=publish_lifecycle(workspace=tmp_path,ctx=_ctx(tmp_path),
        lifecycle_phase="flow_started",flow_name="active_learning",
        is_child_flow=True,intent_contract=contract)
    done=publish_lifecycle(workspace=tmp_path,ctx=_ctx(tmp_path),
        lifecycle_phase="flow_completed",flow_name="active_learning",
        is_child_flow=True,event_summary="已形成并冻结学习交接",intent_contract=contract)
    assert start["suppressed"] and done["ok"]
    assert "已形成并冻结学习交接" in done["message"]


def test_round_message_does_not_claim_future_learning_handoff():
    result = lifecycle_compose(None, {
        "lifecycle_phase": "flow_completed",
        "flow_name": "project_cycle_round",
        "milestone_facts": {
            "round_number": 1,
            "hypothesis": "先建立冻结基线",
            "verified": True,
            "route": "active_learning",
            "reason": "主动学习已完成并冻结 handoff",
            "next_hypothesis": "消费文献建议",
        },
    })
    assert "以后续主动学习 Flow 的真实终态为准" in result["message"]
    assert "已完成并冻结" not in result["message"]


def test_web_lifecycle_uses_single_delivery_channel(tmp_path):
    context = _ctx(tmp_path)
    contract = {"execution_constraints": {
        "notification_mode": "audit",
        "delivery_channels": ["web"],
    }}
    result = publish_lifecycle(
        workspace=tmp_path, ctx=context, lifecycle_phase="event_started",
        flow_name="project_cycle", node_id="execute",
        event_description="开始核验结果", intent_contract=contract)
    assert result["ok"] is True
    delivery = result["delivery"]
    assert [row["channel"] for row in delivery["channel_receipts"]] == ["web"]
    assert delivery["web_visible"] is True and delivery["receipt"]["visible"] is True
    assert not (tmp_path / "state/application/outbound").exists()


def test_v4_uses_only_dedicated_message_events(tmp_path):
    contract={"benchmark":{"protocol_id":"v4_longitudinal_closed_loop_v1"},
              "execution_constraints":{"notification_mode":"standard"}}
    for phase in ("accepted","flow_planned","flow_completed","event_completed"):
        result=publish_lifecycle(workspace=tmp_path,ctx=_ctx(tmp_path),
            lifecycle_phase=phase,flow_name="v4_benchmark_episode",
            node_id="progress_send",intent_contract=contract)
        assert result["suppressed"] is True
        assert result["mode"] == "dedicated_v4_events"
    assert not (tmp_path/"state/application/outbound").exists()
    failed=publish_lifecycle(workspace=tmp_path,ctx=_ctx(tmp_path),
        lifecycle_phase="flow_failed",flow_name="v4_benchmark_episode",
        intent_contract=contract,event_summary="hard gate failed")
    assert failed["ok"] and "hard gate failed" in failed["message"]
