"""Unit tests for partner.routing (deterministic, no model calls)."""

from __future__ import annotations

from partner.routing import (
    DEEP,
    DIRECT_ANSWER,
    PROJECT_ITERATION,
    QUICK,
    build_plan,
    classify_request,
    is_quick,
    load_rules,
    needs_external_retrieval,
    plan_action,
    precomputed_plan,
    profile_of,
)


def test_rules_file_is_loaded():
    rules = load_rules()
    assert rules["profiles"][QUICK]["inline_execute"] is True
    assert rules["profiles"][DEEP]["inline_execute"] is False
    assert "读取" in rules["keyword_tables"]["local_action_words"]


def test_local_read_is_a_quick_work_request():
    decision = classify_request("读取工作区根目录，列出前 5 个条目，并用一句话总结。")
    assert decision.mode == PROJECT_ITERATION
    assert decision.profile == QUICK
    assert decision.research_intent is False
    assert "local action" in decision.reason


def test_local_read_does_not_trigger_external_retrieval():
    assert not needs_external_retrieval("读取工作区根目录，列出前 5 个条目，并用一句话总结。")
    assert not needs_external_retrieval("把 README 读一遍，然后总结三点")
    assert not needs_external_retrieval("查看最近的日志文件，统计错误数")
    assert not needs_external_retrieval("")


def test_research_request_is_deep_work():
    for text in (
        "调研 transformer 长上下文的代表性论文",
        "帮我检索 arXiv 上关于 agent memory 的论文",
        "找一些关于 RSI 的资料",
        "精读这篇文献并给出方法对比",
    ):
        assert needs_external_retrieval(text), text
        decision = classify_request(text)
        assert decision.mode == PROJECT_ITERATION, text
        assert decision.profile == DEEP, text
        assert decision.research_intent is True, text


def test_chat_messages_answer_directly():
    for text in ("你好", "你是谁？", "你为什么这么慢", "谢谢"):
        decision = classify_request(text)
        assert decision.mode == DIRECT_ANSWER, text
        assert decision.profile == QUICK, text


def test_ambiguous_message_is_not_confident():
    decision = classify_request("把这件事再想想")
    assert decision.mode == ""
    assert decision.confident is False


def test_profile_of_reads_intent_contract():
    assert profile_of({"intent_contract": {"profile": "quick"}}) == QUICK
    assert profile_of({"intent_contract": {"execution_constraints": {"profile": "quick"}}}) == QUICK
    assert profile_of({"intent_contract": {}}) == DEEP
    assert is_quick({"intent_contract": {"profile": "quick"}}) is True
    assert is_quick({}) is False


def test_plan_builders():
    quick = build_plan("读取工作区根目录，列出前 5 个条目", QUICK)
    assert len(quick) == 1
    assert "读取工作区根目录" in quick[0]
    deep = build_plan("写一份报告", DEEP, research_intent=True)
    assert len(deep) >= 3
    assert "检索" in deep[0]
    payload = precomputed_plan("读取文件", classify_request("读取工作区根目录"))
    assert payload["source"] == "routing.plan"
    assert payload["profile"] == QUICK
    assert plan_action(payload["steps"]) == payload["steps"][0]


def test_local_file_edit_without_short_action_word_is_quick():
    decision = classify_request(
        "`memory/notes.jsonl` 里有之前踩坑的经验；当前 `config/app.yaml` 的 base_url "
        "端口是 8081，请修复配置并写 answer.json。"
    )
    assert decision.mode == PROJECT_ITERATION
    assert decision.profile == QUICK
    assert "local file target" in decision.reason
    # research wording still wins over the local-file hint
    research = classify_request("阅读 papers/p1.md 这篇论文并写综述")
    assert research.profile == DEEP and research.research_intent is True
