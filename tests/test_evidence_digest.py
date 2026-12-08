"""Contract tests for the deterministic evidence digest / numeric guard."""
from __future__ import annotations

from partner.presentation.evidence_digest import (
    append_missing_numbers,
    build_evidence_digest,
    digest_prompt_block,
    missing_facts,
)


def _outputs():
    return {
        "execute": {
            "semantic_output": {"files": ["service_health_report.json"], "business_delta": True},
            "summary": "探活结果：TCP 连接 54.35ms，根路径 HTTP 200；生成 3 个产物文件。",
        },
        "verify": {
            "semantic_output": {
                "job_total": 39,
                "artifacts_total": 93,
                "distribution": "completed 30/failed 8/running 1",
            },
            "summary": "同项目 job 总数 39（completed 30/failed 8/running 1），产物 93 个。",
        },
    }


def test_digest_extracts_measured_numbers():
    digest = build_evidence_digest(_outputs())
    values = {f["value"] for f in digest["facts"]}
    assert 54.35 in values
    assert 200 in values
    assert 39 in values
    assert 93 in values
    assert digest["sources"] == ["verify", "execute"]


def test_digest_prompt_block_quotes_facts():
    block = digest_prompt_block(build_evidence_digest(_outputs()))
    assert "实测数据" in block
    assert "54.35" in block


def test_digest_empty_outputs_are_a_noop():
    assert build_evidence_digest({})["facts"] == []
    assert digest_prompt_block(build_evidence_digest({})) == ""
    assert append_missing_numbers("见报告。", build_evidence_digest({})) == "见报告。"


def test_numeric_guard_appends_when_message_has_no_numbers():
    digest = build_evidence_digest(_outputs())
    message = "服务检查做完了，具体情况和数值都在报告里。"
    fixed = append_missing_numbers(message, digest)
    assert fixed.startswith(message)
    assert "实测数据：" in fixed
    assert any(token in fixed for token in ("54.35", "200", "39", "93"))


def test_numeric_guard_leaves_message_that_already_quotes_numbers():
    digest = build_evidence_digest(_outputs())
    message = "服务检查做完了：TCP 延迟 54.35ms，根路径返回 HTTP 200。"
    assert append_missing_numbers(message, digest) == message


def test_numeric_guard_tops_up_message_with_a_single_number():
    digest = build_evidence_digest(_outputs())
    message = "服务检查做完了：首页返回 HTTP 200，其余数字都在报告里。"
    fixed = append_missing_numbers(message, digest)
    assert fixed.startswith(message)
    assert "实测数据：" in fixed
    assert "54.35" in fixed or "39" in fixed


def test_missing_facts_reports_gap():
    digest = build_evidence_digest(_outputs())
    missing = missing_facts("都写在报告里了。", digest)
    assert len(missing) >= 2
