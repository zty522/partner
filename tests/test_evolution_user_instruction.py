"""Explicit user change requests are first-class self-evolution targets."""
from __future__ import annotations


def test_user_change_request_detection():
    from partner.events.improvement.improvement import _looks_like_user_change_request

    prompt = ("系统自进化请求：改进 Partner Web 工作台的气泡呈现，"
              "把轨迹链放在正文前，表格做成独立 block。")
    assert _looks_like_user_change_request(prompt)
    assert not _looks_like_user_change_request("调研心肌数字孪生相关论文")


def test_user_instruction_issue_is_explicit_and_not_timestamp():
    from partner.events.improvement.improvement import _user_instruction_issue

    issue = _user_instruction_issue({
        "desired_behavior": "把工作气泡的轨迹链放到正文前面，表格独立可复制",
        "evidence_refs": ["/tmp/request"],
    })
    assert issue["id"].startswith("user-request-")
    assert issue["origin"] == "user_instruction"
    assert issue["user_request"].startswith("把工作气泡")
    assert "timestamp" not in issue["symptom"].lower()
    assert issue["reproducer"]
    assert issue["independent_evaluator"]
