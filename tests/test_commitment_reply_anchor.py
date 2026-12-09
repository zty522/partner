"""Regression: a settled deep reply must open with the work, not the template."""
from partner.events.commitment import (
    _compose_reconciliation_body,
    _settlement_block,
    _settlement_footer,
)

SETTLEMENT = {
    "settlement_id": "settlement_x",
    "settlement_class": "supported",
    "publish_blockers": ["isolated_sample", "single_episode"],
    "improvement_over_baseline": False,
}


def test_settlement_footer_is_one_line():
    footer = _settlement_footer(SETTLEMENT)
    assert "【结算】支持" in footer
    assert "isolated_sample" not in footer
    assert "single_episode" not in footer
    assert "适用范围" in footer
    assert "\n" not in footer


def test_draft_comes_first_when_it_does_not_contradict():
    draft = "我读了 3 份 README，结论是它们都停留在 harness 层。"
    body = _compose_reconciliation_body(SETTLEMENT, draft, False)
    assert body.startswith(draft)
    assert "【结算】" in body
    assert not body.startswith("本轮结论")
    assert "以下是本轮的执行说明" not in body
    assert _settlement_block(SETTLEMENT) not in body


def test_contradiction_keeps_the_draft_first_but_flags_the_mismatch():
    draft = "本轮核验发现手头语料里没有 RSI 的直接证据。"
    body = _compose_reconciliation_body(SETTLEMENT, draft, True)
    assert body.startswith(draft)
    assert not body.startswith("本轮结论")
    assert "【结算】支持" in body
    assert "差异已记入日志" in body


def test_empty_draft_falls_back_to_verdict():
    body = _compose_reconciliation_body(SETTLEMENT, "", False)
    assert body.startswith("本轮结论：支持")
