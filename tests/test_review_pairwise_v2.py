"""P3 pairwise preference for output checks (too_brief_reply/overlong_reply)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from partner.evolution import review_items, review_pairwise, review_store


class FakeProvider:
    def __init__(self, content="先给结论。这是改进后的回复。因为原回复缺少依据，所以这里补一句依据。"):
        self.content = content
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        return SimpleNamespace(content=self.content)


def _ws(tmp_path):
    (tmp_path / "share/review").mkdir(parents=True)
    review_items.save_items(tmp_path, [{
        "item_id": "item_brief_1", "check_id": "too_brief_reply", "class_id": "too_brief_reply",
        "user_msg": "解释递归", "reply": "就是函数调用自身。", "label_kind": "preference",
        "user_label": "", "observed": [], "status": "pending_label",
    }, {
        "item_id": "item_decision_1", "check_id": "misattached_artifact", "class_id": "misattached_artifact",
        "user_msg": "解释", "reply": "x", "label_kind": "decision", "user_label": "",
        "observed": [], "status": "pending_label",
    }])
    return tmp_path


def test_generate_pair_and_user_choice_is_one_shot(tmp_path):
    ws = _ws(tmp_path)
    provider = FakeProvider()
    out = review_pairwise.generate_pair(ws, "item_brief_1", provider=provider)
    assert out["ok"] and provider.calls == 1
    pair = out["pair"]
    assert pair["a"]["text"] == "就是函数调用自身。" and "结论" in pair["b"]["text"]
    assert pair["status"] == "pending"
    again = review_pairwise.generate_pair(ws, "item_brief_1", provider=provider)
    assert again["reused"] is True and provider.calls == 1
    chosen = review_pairwise.choose_pair(ws, pair["pair_id"], "B")
    assert chosen["pair"]["choice"] == "B" and chosen["pair"]["status"] == "chosen"
    with pytest.raises(PermissionError):
        review_pairwise.choose_pair(ws, pair["pair_id"], "A")
    assert review_items.get_item(ws, "item_brief_1")["user_label"] in (None, "")
    assert review_pairwise.preference_summary(ws)["by_check"]["too_brief_reply"] == {"A": 0, "B": 1}
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_pair_rejects_decision_check_and_reports_provider_failure(tmp_path):
    ws = _ws(tmp_path)
    with pytest.raises(ValueError):
        review_pairwise.generate_pair(ws, "item_decision_1", provider=FakeProvider())

    class Bad:
        async def chat(self, *a, **k):
            raise RuntimeError("boom")

    out = review_pairwise.generate_pair(ws, "item_brief_1", provider=Bad())
    assert out["ok"] is False and "boom" in out["error"]
    assert review_pairwise.load_pairs(ws) == []
    with pytest.raises(KeyError):
        review_pairwise.choose_pair(ws, "nope", "A")
