"""Regression (2026-12-10): the critic must not deny evidence the round produced.

Real sample: execute produced `rsi_coding_agents_2026_review.json` with three
points and two relevant sources, but message_critic (which had not been fed the
review artifact) rewrote the bubble into "无法确认现有语料是否足以覆盖…".
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from partner.events.report import presentation as module
from partner.events.report.presentation import messages as presentation_messages


DRAFT = ("你好，2026 年 RSI 在 coding agent 上的代表工作走了两条互补路线："
         "数据侧把自我改进限制在采集调度层，治理侧用有限授权合同与证据包做验收刹车。")


def _params(**outputs):
    return {"request": "调研 2026 年 RSI 在 coding agent 上的工作",
            "message": DRAFT,
            "flow_outputs": outputs or {
                "execute": {"status": "completed",
                            "summary": "三条要点：数据侧有界自改进；治理侧验收刹车；风险是分布与归因。",
                            "semantic_output": {"business_delta": True,
                                                "files": ["rsi_review.json"]}},
                "verify": {"status": "completed",
                           "semantic_output": {"verified": True}},
            }}


def test_has_execution_evidence_accepts_outputs_and_sources():
    assert module._has_execution_evidence(_params()) is True
    assert module._has_execution_evidence({"flow_outputs": {
        "source_retrieve": {"semantic_output": {"sources": [{"url": "https://arxiv.org/abs/1"}]}},
    }}) is True
    assert module._has_execution_evidence({"flow_outputs": {}}) is False


def test_downgrade_rejected_only_with_real_evidence():
    revision = {"accepted": True, "revised_message": "本次无法确认现有语料是否足以覆盖，暂不能可靠综述。"}
    assert module._critic_downgrade_rejected(revision, _params()) is True
    # No evidence -> a cautious rewrite is allowed.
    assert module._critic_downgrade_rejected(revision, {"message": DRAFT, "flow_outputs": {}}) is False
    # A neutral revision is not a downgrade.
    assert module._critic_downgrade_rejected(
        {"accepted": True, "revised_message": "数据侧与治理侧两条路线互补。"}, _params()) is False
    # Already-cautious drafts are not "downgraded".
    cautious = dict(_params())
    cautious["message"] = "本次无法确认语料是否足够，暂不综述。"
    assert module._critic_downgrade_rejected(revision, cautious) is False


def test_evidence_derived_message_quotes_execute_summary():
    text = module._evidence_derived_message(_params())
    assert "三条要点" in text
    assert len(text) <= 400
    assert module._evidence_derived_message({"flow_outputs": {}}) == ""


class _Ctx(SimpleNamespace):
    pass


def _ctx(tmp_path):
    return _Ctx(workspace=str(tmp_path), job_id="", flow_id="", request="调研",
                event_deadline=None)


def test_critic_retries_after_evidence_denial(monkeypatch, tmp_path):
    calls = {"n": 0}

    def fake_call(ctx, purpose="", prompt=""):
        calls["n"] += 1
        if "【更正】" in prompt:
            return ('{"accepted":true,"problems":[],"revised_message":"",'
                    '"unsupported_claims":[]}', {})
        return ('{"accepted":true,"problems":[],"revised_message":'
                '"本次无法确认现有语料是否足以覆盖，暂不能可靠综述。",'
                '"unsupported_claims":["缺少证据"]}', {})

    monkeypatch.setattr(presentation_messages, "call_model", fake_call)
    result = module.message_critic(_ctx(tmp_path), _params())
    assert calls["n"] >= 2
    assert "无法确认现有语料" not in result["message"]
    assert "两条互补路线" in result["message"]


def test_critic_uses_evidence_derived_message_when_it_keeps_denying(monkeypatch, tmp_path):
    def fake_call(ctx, purpose="", prompt=""):
        return ('{"accepted":true,"problems":[],"revised_message":'
                '"本次无法确认现有语料是否足以覆盖，暂不能可靠综述。",'
                '"unsupported_claims":["缺少证据"]}', {})

    monkeypatch.setattr(presentation_messages, "call_model", fake_call)
    result = module.message_critic(_ctx(tmp_path), _params())
    assert result.get("format_degraded") is True
    assert "三条要点" in result["message"]
    assert "无法确认" not in result["message"]


def test_guard_replaces_wholesale_evidence_denial():
    text = "本次无法确认现有语料是否足以覆盖 coding agent 主题，暂不能可靠综述。"
    guarded = module.guard_evidence_denial(text, _params())
    assert "无法确认" not in guarded
    assert "三条要点" in guarded


def test_guard_keeps_partial_caution_and_plain_text():
    # A single cautious claim is allowed while the round has other evidence.
    partial = "三条要点已给出，但其中一条的样本量证据不足，无法确认其显著性。"
    assert module.guard_evidence_denial(partial, _params()) == partial
    # No execution evidence -> never invents a message.
    assert module.guard_evidence_denial(
        "无法确认现有语料是否足够。", {"flow_outputs": {}}) == "无法确认现有语料是否足够。"
    # Already substantive text is untouched.
    plain = "三条要点已整理，相关产物见附件。"
    assert module.guard_evidence_denial(plain, _params()) == plain
