"""Generic semantic entry decisions for inline content vs real work."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.routing import classify_request
from partner.runtime import entry_decision
from partner.runtime.event_worker import EventWorker
from partner.web import turn


def _direct(reply: str, **extra) -> str:
    return json.dumps({"mode": "direct_answer", "profile": "quick", "reply": reply, **extra},
                      ensure_ascii=False)


def test_code_example_is_one_semantic_call_with_explanation_contract(tmp_path):
    prompts = []
    reply = "下面是一个递归阶乘示例：\n\n```python\ndef fact(n):\n    return 1 if n <= 1 else n * fact(n - 1)\n```"
    def respond(workspace, provider, prompt):
        prompts.append(prompt)
        return _direct(reply)
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="写一个递归代码给我看", chat=respond)
    assert result["mode"] == "direct_answer"
    assert result["reply"] == reply
    assert len(prompts) == 1
    assert "原理、终止条件或用法" in prompts[0]
    assert "只给代码" in prompts[0]
    assert "不得当成执行任务" in prompts[0]


def test_only_code_request_respects_model_reply_verbatim(tmp_path):
    code = "```python\ndef identity(x):\n    return x\n```"
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="只给代码，不要解释：identity 函数",
        chat=lambda *args: _direct(code))
    assert result["mode"] == "direct_answer"
    assert result["reply"] == code


def test_explaining_code_is_direct_answer_not_execution(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="解释一下这段代码是什么意思：return x + 1",
        chat=lambda *args: _direct("这行返回参数加一。"))
    assert result["mode"] == "direct_answer"
    assert result["reply"] == "这行返回参数加一。"


@pytest.mark.parametrize("request_text", [
    "写一个 Python 脚本并运行一下",
    "把代码写入 demo.py",
    "读取当前目录的文件给我看",
])
def test_real_work_contract_is_preserved(request_text):
    assert classify_request(request_text).mode == "project_iteration"


def test_unparseable_direct_model_reply_is_kept_as_answer(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="用一句话解释递归",
        chat=lambda *args: "递归就是函数调用自身。")
    assert result["mode"] == "direct_answer"
    assert "递归" in result["reply"]


def test_explanation_of_action_code_stays_direct(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="解释这段读取文件的代码是什么意思：with open(path) as f: ...",
        chat=lambda *args: _direct("这段代码打开文件并读取内容。"))
    assert result["mode"] == "direct_answer"


def test_explanation_plus_execution_keeps_work_boundary(tmp_path):
    def plan(workspace, provider, prompt):
        return json.dumps({"mode": "project_iteration", "profile": "quick",
                           "plan": ["解释代码", "运行代码"]})
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="解释这段读取文件的代码，然后实际运行一下", chat=plan)
    assert result["mode"] == "project_iteration"
    assert result["plan"]


def test_model_direct_answer_wins_over_keyword_hint(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="读取并解释这段代码的含义",
        chat=lambda *args: _direct("这段代码读取文件并返回内容。"))
    assert result["mode"] == "direct_answer"


def test_malformed_model_output_falls_back_to_rule_for_explicit_work(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="写一个 Python 脚本并运行一下",
        chat=lambda *args: "我会创建并运行它。")
    assert result["mode"] == "project_iteration"
    assert result["plan"]


def test_upload_cannot_take_inline_route(tmp_path):
    result = entry_decision.decide_turn(
        workspace=tmp_path, text="解释我上传的代码", has_attachments=True,
        chat=lambda *args: _direct("chat"))
    assert result["mode"] == "project_iteration"


def test_generic_entry_worker_hands_direct_reply_to_direct_flow(tmp_path, monkeypatch):
    reply = "```python\ndef down(n):\n    return n - 1\n```"
    def respond(workspace, provider, prompt):
        return _direct(reply)
    monkeypatch.setattr(entry_decision, "_default_chat", respond)
    job = SimpleNamespace(job_id="job_inline", request="写一个递减函数示例",
                          intent_contract={"entry": "turn"}, metadata={}, attachments=[],
                          flow_type="project_iteration", route="", status="queued")
    worker = SimpleNamespace(root=tmp_path, _save_job=lambda job: None,
                             _write_terminal_trace=lambda job: None)
    # U1/U2: no in-place completion in the entry decision; the reply is handed
    # to the real direct_answer flow (flow switch is exercised in test_entry_decision).
    assert EventWorker._apply_entry_decision(worker, job) is False
    assert job.status != "completed"
    assert job.intent_contract["entry_flow"] == "direct_answer"
    assert job.intent_contract["entry_reply"] == reply


def test_simple_example_suppresses_audit_attachments():
    rows = [{"path": name, "kind": "report_markdown"}
            for name in ("run_evidence.md", "执行结果.md", "调研结论.md")]
    assert turn._bubble_artifacts(rows, "写一个递归代码给我看") == []
    assert not turn._wants_explicit_artifact("给我一些建议")
    assert turn._wants_explicit_artifact("请导出报告")
