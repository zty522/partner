"""Governed preferences -> user-level contract/style hints."""
from __future__ import annotations


def test_effective_preferences_merge_personalize_signals(tmp_path):
    from partner.evolution.preference_runtime import effective_preferences
    from partner.evolution.user_signals import record_signal

    record_signal(tmp_path, "preference", "简短回答", consent="personalize",
                  user_scope="u1", metadata={"preference_key": "verbosity", "value": "brief"})
    record_signal(tmp_path, "preference", "英文回答", consent="personalize",
                  user_scope="u1", metadata={"preference_key": "language", "value": "en"})
    record_signal(tmp_path, "preference", "不授权", consent="improve",
                  user_scope="u1", metadata={"preference_key": "verbosity", "value": "detailed"})
    prefs = effective_preferences(tmp_path, "u1")
    assert prefs["verbosity"] == "brief"
    assert prefs["language"] == "en"
    hint = __import__("partner.evolution.preference_runtime", fromlist=[
        "style_hint"]).style_hint(prefs)
    assert "简洁" in hint and "英文" in hint


def test_preferences_apply_to_contract_without_touching_flow_fields(tmp_path):
    from partner.evolution.preference_runtime import apply_preferences_to_contract

    contract = {"profile": "deep", "workstream_type": "research_brief",
                "execution_constraints": {"profile": "deep"}}
    updated = apply_preferences_to_contract(contract, {"verbosity": "brief", "language": "zh"})
    assert updated["profile"] == "deep"
    assert updated["workstream_type"] == "research_brief"
    assert updated["user_preferences"]["verbosity"] == "brief"
    assert "简洁" in updated["response_style_hint"]
