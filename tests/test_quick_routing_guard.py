"""quick_action must stay a bounded-local-action lane, never a universal fast path."""
from __future__ import annotations

from partner.routing import DEEP, PROJECT_ITERATION, QUICK, classify_request


def test_local_bounded_actions_use_quick():
    for text in (
        "读取工作区 data/ 目录，列出前 5 个条目并写 submission.json",
        "修改 config/app.yaml 的 timeout 为 45，运行测试并写回执",
        "统计 logs/ 目录下错误行数，写进 summary.txt",
    ):
        decision = classify_request(text)
        assert decision.mode == PROJECT_ITERATION, text
        assert decision.profile == QUICK, text
        assert decision.research_intent is False, text


def test_research_and_project_work_never_use_quick():
    research = (
        "调研 transformer 长上下文的代表性论文",
        "检索并综述 2026 年 RSI 在 coding agent 上的工作",
        "阅读 papers/ 下的论文并做跨篇比较",
        "查找最新文献并给出研究进展",
    )
    for text in research:
        decision = classify_request(text)
        assert decision.profile == DEEP, text
        assert decision.research_intent is True, text
    project = (
        "修复登录模块的 bug 并部署",
        "继续推进项目迭代，把风险控制落到代码里",
        "分析最近的失败日志并给出改进方案",
    )
    for text in project:
        decision = classify_request(text)
        assert decision.profile != QUICK, text


def test_quick_lane_requires_quick_profile_and_no_research_intent():
    # Mirrors the service-level guard: a quick profile alone is not enough to
    # select quick_action when the contract declares research intent.
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "partner/application/service.py").read_text(encoding="utf-8")
    assert "and not intent_contract.get('research_intent')" in source


def test_quick_action_flow_missing_falls_back_to_project_iteration():
    from partner.application.service import flow_definition_with_fallback

    class Registry:
        def get(self, name):
            if name == "quick_action":
                raise KeyError(name)
            return {"name": name}

    definition, flow_name = flow_definition_with_fallback(Registry(), "quick_action")
    assert flow_name == "project_iteration"
    assert definition["name"] == "project_iteration"

    class Missing:
        def get(self, name):
            raise KeyError(name)

    try:
        flow_definition_with_fallback(Missing(), "research_brief")
    except KeyError:
        pass
    else:  # pragma: no cover
        raise AssertionError("non-quick flows must not fall back")
