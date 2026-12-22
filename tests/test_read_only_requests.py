"""Read-only requests: answered by the answer itself, no artifact registration.

User report 2026-12-22: asking Partner to read the DSH "lung_twin" session
ended with "未获得可验证的业务数据，不计为推进" + "本次运行没有登记产物" +
a "【阶段总结】支持…" footer.  Reading the conversation (a purely informational
request) must not be judged by the write-task evidence gate.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from partner.events import project
from partner.events.commitment import commitment_reply_reconcile
from partner.routing import request_is_read_only
from partner.web.turn import compose_work_text


# ---------------------------------------------------------------------------
# classifier
# ---------------------------------------------------------------------------

def test_read_only_classifier_accepts_informational_requests():
    for text in (
        "看看电脑上的dsh的“lung_twin”这个对话",
        "读取工作区根目录，列出前 5 个条目，并用一句话总结。",
        "帮我总结一下这篇论文",
        "列一下桌面上的文件",
        "分析一下这个数据",
        "看看这篇文章讲了什么",
        "读一下 D:\\Partner\\workspace\\README.md 并告诉我有哪些章节",
    ):
        assert request_is_read_only(text) is True, text


def test_read_only_classifier_rejects_action_requests():
    for text in (
        "把excel打开截张图给我",
        "新建一个文件 note.txt 并写入 hello",
        "生成一份月度报告",
        "看看并修复这个 bug",
        "运行一下测试",
        "打开记事本输入 hello",
        "把结果写到 D:\\out.txt",
        "看一下我电脑上登的微信的文件传输助手里面今天发的消息，有视频和文献啥的，都打开看看",
        "帮我把这个文件改成英文",
        "",
    ):
        assert request_is_read_only(text) is False, text


# ---------------------------------------------------------------------------
# outcome_verify: the read answer is the deliverable
# ---------------------------------------------------------------------------

def _read_request(text: str = "看看电脑上的dsh的“lung_twin”这个对话") -> dict:
    return {"original_request": text, "request": text}


def _execute_out(*, ok: bool = True, status: str = "completed", answer: str = "找到了…") -> dict:
    return {
        "ok": ok,
        "status": status,
        "summary": answer[:500],
        "outcome": answer,
        "executed_capability": "project.agent_action",
        "business_delta": False,
        "semantic_output": {
            "result": answer,
            "business_delta": False,
            "execution_contract": {"conformant": True, "read_only": True,
                                   "required_output_root": ""},
            "artifact_checks": [],
            "all_artifact_checks": [],
            "declared_artifacts": [],
        },
    }


def _verify_params(execute_out: dict, request: dict) -> dict:
    return {
        "previous": {"semantic_output": dict(execute_out["semantic_output"])},
        "flow_outputs": {"execute": execute_out},
        "intent_contract": request,
        "request": request["original_request"],
    }


def test_outcome_verify_accepts_read_only_answer(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test",
                          working_dir=str(tmp_path), started_at="")
    out = project.outcome_verify(ctx, _verify_params(_execute_out(), _read_request()))
    sem = out["semantic_output"]
    assert sem["verified"] is True
    assert sem["read_task_verified"] is True
    assert sem["task_kind"] == "read_task"
    assert out["business_delta"] is True
    assert "只读任务已完成" in out["summary"]
    assert "未获得可验证" not in out["summary"]
    assert sem["verdict_report"]["fail_layer"] is None
    assert sem["verdict_report"]["missing_evidence"] == []


def test_outcome_verify_rejects_failed_read_execution(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test",
                          working_dir=str(tmp_path), started_at="")
    failed = _execute_out(ok=False, status="failed", answer="")
    failed["error"] = "FileNotFoundError: [WinError 3]"
    out = project.outcome_verify(ctx, _verify_params(failed, _read_request()))
    sem = out["semantic_output"]
    assert sem["verified"] is False
    assert sem["read_task_verified"] is False
    assert "未获得可验证的业务数据" in out["summary"]


def test_outcome_verify_keeps_write_gate_for_write_requests(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test",
                          working_dir=str(tmp_path), started_at="")
    request = {"original_request": "生成一份月度报告", "request": "生成一份月度报告"}
    out = project.outcome_verify(ctx, _verify_params(_execute_out(), request))
    sem = out["semantic_output"]
    # No declared business artifact => the write-task gate still rejects it.
    assert sem["verified"] is False
    assert sem["read_task_verified"] is False
    assert "未获得可验证的业务数据" in out["summary"]


# ---------------------------------------------------------------------------
# bubble text: no "没有登记产物" notice for a read-only answer
# ---------------------------------------------------------------------------

def test_read_only_bubble_has_no_no_artifact_notice():
    result = {"kind": "work", "status": "completed", "elapsed_seconds": 12.0,
              "summary": "已经定位到了。\n\n只读任务已完成（已读取并作答，无需登记产物）",
              "artifacts": [], "read_only": True}
    text = compose_work_text(result)
    assert "本次运行没有登记产物" not in text
    assert "只读任务已完成" in text


def test_write_bubble_keeps_no_artifact_notice():
    result = {"kind": "work", "status": "completed", "elapsed_seconds": 12.0,
              "summary": "未获得可验证的业务数据，不计为推进", "artifacts": []}
    text = compose_work_text(result)
    assert "本次运行没有登记产物" in text


# ---------------------------------------------------------------------------
# reply reconcile: no settlement footer on a read-only answer
# ---------------------------------------------------------------------------

def _settlement_workspace(tmp_path, job_id: str = "job_test"):
    root = tmp_path / "state" / "commitments" / f"event_flow_{job_id}" / f"bet_{job_id}"
    (root / "settlement").mkdir(parents=True, exist_ok=True)
    (root / "state.json").write_text("{}", encoding="utf-8")
    (root / "settlement" / "settlement_1.json").write_text(json.dumps({
        "settlement_id": "stl_bet_job_test_r1",
        "settlement_class": "supported",
        "publish_blockers": ["isolated_sample", "single_episode"],
    }), encoding="utf-8")


def _reconcile_params(request_text: str, draft: str) -> dict:
    return {"flow_outputs": {"deduplicate": {"message": draft}},
            "intent_contract": {"original_request": request_text},
            "request": request_text}


def test_read_only_reply_keeps_draft_without_settlement_footer(tmp_path):
    _settlement_workspace(tmp_path)
    ctx = SimpleNamespace(job_id="job_test", workspace=str(tmp_path))
    draft = "已经定位到了 lung_twin实验 会话。\n\n只读任务已完成（已读取并作答，无需登记产物）。"
    out = commitment_reply_reconcile(
        ctx, _reconcile_params("看看电脑上的dsh的“lung_twin”这个对话", draft))
    message = out["settlement_message"]
    assert message == draft
    assert "【结算】" not in message and "【阶段总结】" not in message
    assert out["draft_mentions_verdict"] is False or "settlement_class" not in message


def test_write_reply_still_gets_settlement_footer(tmp_path):
    _settlement_workspace(tmp_path)
    ctx = SimpleNamespace(job_id="job_test", workspace=str(tmp_path))
    draft = "已生成报告 output/report.md。\n【产出】已生成数据文件"
    out = commitment_reply_reconcile(
        ctx, _reconcile_params("生成一份月度报告", draft))
    message = out["settlement_message"]
    assert "【结算】" in message
    assert "settlement_class=supported" in message


# ---------------------------------------------------------------------------
# 2026-12-22 follow-ups: DSML-wrapped JSON commands, flow save retry,
# unparsed tool markup is not a read answer
# ---------------------------------------------------------------------------

def test_extract_commands_reads_json_embedded_in_dsml_noise():
    from partner.adapters.adapter import AgentAdapter

    raw = (
        "to=project.action_execute\n"
        '{"command": "python3 -c \'print(1)\'", "description": "demo"}\n'
        "</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n"
        "</\uff5c\uff5cDSML\uff5c\uff5c invoke>\n"
        "</\uff5c\uff5cDSML\uff5c\uff5c calls>"
    )
    assert AgentAdapter._extract_commands(raw) == ["python3 -c 'print(1)'"]


def test_extract_commands_keeps_bash_and_fenced_json_dialects():
    from partner.adapters.adapter import AgentAdapter

    assert AgentAdapter._extract_commands("先看看\n<bash>echo hi</bash>") == ["echo hi"]
    fenced = '说明\n```json\n{"command": "ls -la"}\n```'
    assert AgentAdapter._extract_commands(fenced) == ["ls -la"]


def test_extract_commands_reads_any_invoke_carrying_a_command_parameter():
    from partner.adapters.adapter import AgentAdapter

    raw = (
        '<\uff5c\uff5cDSML\uff5c\uff5c calls>\n'
        '<\uff5c\uff5cDSML\uff5c\uff5c invoke name="exec">\n'
        '<\uff5c\uff5cDSML\uff5c\uff5c parameter name="command" string="true">echo hi</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n'
        '<\uff5c\uff5cDSML\uff5c\uff5c parameter name="timeout" string="true">60</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n'
        '</\uff5c\uff5cDSML\uff5c\uff5c invoke>\n'
        '</\uff5c\uff5cDSML\uff5c\uff5c calls>'
    )
    assert AgentAdapter._extract_commands(raw) == ["echo hi"]


def test_outcome_verify_rejects_unparsed_tool_markup_as_read_answer(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test",
                          working_dir=str(tmp_path), started_at="")
    raw_markup = (
        'to=project.action_execute\n'
        '{"command": "python3 - <<\'EOF\'\\nprint(1)\\nEOF"}\n'
        "</\uff5c\uff5cDSML\uff5c\uff5c parameter>"
    )
    out = project.outcome_verify(
        ctx, _verify_params(_execute_out(answer=raw_markup), _read_request()))
    sem = out["semantic_output"]
    assert sem["read_task_verified"] is False
    assert sem["verified"] is False
    assert "未获得可验证的业务数据" in out["summary"]


def test_flow_save_retries_transient_permission_error(tmp_path, monkeypatch):
    from pathlib import Path

    from partner.event_fabric.flows import EventFlowState, EventFlowStore

    store = EventFlowStore(tmp_path)
    state = EventFlowState(
        flow_id="flow_retry", flow_type="quick_action", definition_version="1.0.0",
        catalog_version="test", task_id="job_retry", project_id="p", instance_id="i",
        ready_node_ids=[], current_event_id="evt_test", status="running",
    )
    real_replace = Path.replace
    calls = {"n": 0}

    def flaky_replace(self, target):
        if self.name.startswith("flow_retry.tmp."):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError(13, "Access is denied", str(target))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    path = store.save(state)
    assert calls["n"] == 3
    assert path.exists()
