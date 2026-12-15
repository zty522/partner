from __future__ import annotations

from partner.protocol.reply_rubric import evaluate_reply


def test_adequate_reply_has_three_sentences_and_reason():
    r = evaluate_reply("递归是函数调用自身。它把大问题拆成同构小问题。因为每次规模下降，所以最终会到达终止条件。")
    assert r["label"] == "adequate" and r["sentences"] >= 3 and r["has_reason"]


def test_brief_reply_or_internal_text_is_brief():
    assert evaluate_reply("就是这样。")["label"] == "brief"
    assert evaluate_reply("这是答案。因为原因。JSON mode=flow_type job_1。")["label"] == "brief"
