"""Governed user signals: consent, privacy redaction, aggregation."""
from __future__ import annotations


def test_record_signal_requires_valid_kind_consent_privacy(tmp_path):
    from partner.evolution.user_signals import record_signal

    assert record_signal(tmp_path, "nope", "x")["ok"] is False
    assert record_signal(tmp_path, "need", "x", consent="bad")["ok"] is False
    assert record_signal(tmp_path, "need", "x", privacy="bad")["ok"] is False
    result = record_signal(tmp_path, "need", "需要导出报告",
                           consent="improve", privacy="private",
                           metadata={"need_key": "export_report"})
    assert result["ok"] is True
    record = result["signal"]
    assert record["consent_improve"] is True and record["consent_personalize"] is False
    assert record["hash"] and record["id"].startswith("sig_")


def test_signal_redacts_private_paths_and_chains_hashes(tmp_path):
    from partner.evolution.user_signals import list_signals, record_signal

    first = record_signal(tmp_path, "capability_gap",
                          "读取 /home/example/secret 时失败",
                          consent="improve")
    second = record_signal(tmp_path, "need", "另一个需求", consent="improve")
    rows = list_signals(tmp_path)
    assert "[redacted]" in rows[0]["summary"]
    assert rows[1]["prev_hash"] == rows[0]["hash"]
    assert second["signal"]["hash"] != first["signal"]["hash"]


def test_aggregate_needs_only_consented_and_min_count(tmp_path):
    from partner.evolution.user_signals import aggregate_needs, record_signal

    for index in range(3):
        record_signal(tmp_path, "capability_gap", f"需要批量导出 {index}",
                      consent="improve", user_scope=f"u{index}",
                      metadata={"need_key": "batch_export"})
    record_signal(tmp_path, "capability_gap", "需要批量导出但未授权",
                  consent="none", metadata={"need_key": "batch_export"})
    record_signal(tmp_path, "need", "单次需求", consent="improve",
                  metadata={"need_key": "single"})
    groups = aggregate_needs(tmp_path, min_count=2)
    assert len(groups) == 1
    assert groups[0]["need_key"] == "batch_export"
    assert groups[0]["count"] == 3
    assert groups[0]["users"] == ["u0", "u1", "u2"]


def test_preferences_require_personalize_consent(tmp_path):
    from partner.evolution.user_signals import record_signal, summarize_preferences

    record_signal(tmp_path, "preference", "用户喜欢简短回答", consent="personalize",
                  user_scope="u1", metadata={"preference_key": "answer_length", "value": "short"})
    record_signal(tmp_path, "preference", "用户喜欢表格", consent="improve",
                  user_scope="u2", metadata={"preference_key": "format", "value": "table"})
    prefs = summarize_preferences(tmp_path, user_scope="u1")
    assert prefs["count"] == 1
    assert prefs["preferences"]["answer_length"]["value"] == "short"
