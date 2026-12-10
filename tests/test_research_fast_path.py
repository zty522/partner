"""G5 latency: deterministic research fast path (routing + handler skips)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from partner.routing import research_fast_request


def test_research_fast_request_distinguishes_review_from_project_work():
    assert research_fast_request("检索并综述 2026 年 RSI（递归自我改进）在 coding agent 上的工作") is True
    assert research_fast_request("调研这个方向的最新论文") is True
    assert research_fast_request("学习这个仓库并把改进落地到我们的代码") is False
    assert research_fast_request("修复这个 bug 并部署") is False
    assert research_fast_request("继续推进项目迭代") is False
    assert research_fast_request("你好") is False


def test_input_eligibility_is_deterministic_in_research_fast_flow(tmp_path, monkeypatch):
    from partner.events import cycle

    def _boom(*args, **kwargs):
        raise AssertionError("research fast flow must not call the eligibility model")

    monkeypatch.setattr(cycle, "call_model", _boom)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_fast1", request="")
    params = {
        "intent_contract": {"flow_hint": "research_explain"},
        "flow_outputs": {"input_resolve": {"semantic_output": {
            "resolved_inputs": [{"path": str(tmp_path / "notes.md")}]}}},
    }
    value = cycle.input_eligibility(ctx, params)
    assert value["ok"] is True
    assert value["token_usage"] == {}
    decisions = value["semantic_output"]["decisions"]
    assert decisions and decisions[0]["eligible"] is True


def test_report_pdf_skips_when_not_requested(tmp_path):
    from partner.events.research import research_explain

    ctx = SimpleNamespace(workspace=str(tmp_path), request="综述一下这个方向")
    value = research_explain.report_pdf(ctx, {"report_policy": "none",
                                              "flow_outputs": {}})
    assert value["status"] == "skipped"
    assert value["semantic_output"]["skipped"] is True


def test_pdf_render_and_send_skip_when_upstream_skipped(tmp_path):
    from partner.events.delivery import send_pdf
    from partner.events.report.presentation.pdf import pdf_render

    ctx = SimpleNamespace(workspace=str(tmp_path), request="综述一下这个方向")
    upstream = {"report_pdf": {"semantic_output": {"skipped": True,
                                                    "reason": "not requested"}}}
    rendered = pdf_render(ctx, {"upstream": upstream, "flow_outputs": {}})
    assert rendered["status"] == "skipped"
    sent = send_pdf(ctx, {"upstream": {"render": {"semantic_output": {"skipped": True}}},
                          "flow_outputs": {}})
    assert sent["status"] == "skipped" and sent["delivered"] is False
