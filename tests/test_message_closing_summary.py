"""Regression: one closing summary per outbound message.

2026-12-09 实机证据（conv_8b97a13045e8）：compose 正文后带「【结算】…」页脚，
消息净化把「结算」改写成「阶段总结」，投递前的 DoD 兜底没把它认成总结，于是再补
一句「一句话总结：<页脚原文>」，气泡末尾出现两条重复总结。这里固定修复后的行为：
结算页脚算收束句；兜底只补一次，且不拿页脚/列表/产物链接当总结内容。
"""
from partner.events.message_sanitizer import sanitize_message
from partner.quality.dod import check_message, ensure_closing_summary, summary_found

BODY = ("你好，按现有可核验材料，当前未取得主题匹配的论文清单与摘要证据，"
        "暂不能给出经核实的结论，也不能把邻近工作当作闭环实证。")
FOOTER_SANITIZED = "【阶段总结】支持（settlement_class=supported）；适用范围：仅隔离样本与单次运行，尚未对外发布。"
FOOTER_RAW = "【结算】支持（settlement_class=supported）；适用范围：仅隔离样本与单次运行，尚未对外发布。"
REQUEST = "调研 2026 年 RSI 在 coding agent 上的代表性工作"


def test_sanitized_settlement_footer_counts_as_closing_summary():
    result = check_message(BODY + "\n" + FOOTER_SANITIZED, REQUEST)
    assert result["summary_found"] is True
    assert "缺'一句话总结'收束句" not in result["issues"]


def test_settlement_footer_variants_count_as_summary():
    assert summary_found(BODY + "\n【结算】未通过（与预期不符）。") is True
    assert summary_found(BODY + "\n结算：支持。") is True
    assert summary_found(BODY + "\n阶段总结：支持。") is True
    assert summary_found(BODY) is False


def test_sanitizer_rewrite_keeps_footer_recognized():
    rewritten = sanitize_message(FOOTER_RAW)
    assert "阶段总结" in rewritten
    assert summary_found(BODY + "\n" + rewritten) is True


def test_footer_is_not_duplicated_by_fallback():
    text = BODY + "\n" + FOOTER_SANITIZED
    assert ensure_closing_summary(text) == text
    assert (BODY + "\n" + FOOTER_RAW).count("一句话总结") == 0


def test_fallback_adds_exactly_one_closing_summary():
    out = ensure_closing_summary(BODY)
    assert out.count("一句话总结") == 1
    assert out.startswith(BODY)
    assert out.endswith("一句话总结：" + BODY.rstrip("。"))


def test_fallback_leaves_existing_summary_untouched():
    text = BODY + "\n一句话总结：未取得匹配证据，结论待核实。"
    assert ensure_closing_summary(text) == text


def test_fallback_skips_acknowledgement_messages():
    text = "已收到你的任务，我先读取工作区根目录，再列出前 5 个条目并落盘。"
    assert ensure_closing_summary(text) == text


def test_fallback_skips_short_messages():
    assert ensure_closing_summary("好的，已处理。") == "好的，已处理。"


def test_fallback_never_copies_link_or_list_line_as_summary():
    text = BODY + "\n\n产物：\n- [调研结论.md](/api/artifacts/artifact_1/download)"
    assert ensure_closing_summary(text) == text
