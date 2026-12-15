"""Pure decision policy used by T7/T8 protocol experiments."""
from __future__ import annotations

from partner.protocol.artifact_policy import decide_attachment

ARTIFACTS = [
    {"name": "report.md", "kind": "report_markdown"},
    {"name": "evidence_extract.txt", "kind": "run_summary"},
]


def test_baseline_attaches_on_explicit_and_research_only():
    assert decide_attachment("给我一份报告", "好的", ARTIFACTS, variant="baseline")["attach"] is True
    auto = decide_attachment("帮我调研一下", "ok", ARTIFACTS, variant="baseline", external_retrieval=True)
    assert auto["attach"] is True and auto["reason"] == "external_retrieval"
    plain = decide_attachment("你好", "你好！", ARTIFACTS, variant="baseline")
    assert plain["attach"] is False


def test_claim_only_attaches_on_explicit_request():
    auto = decide_attachment("帮我调研一下", "ok", ARTIFACTS, variant="claim", external_retrieval=True)
    assert auto["attach"] is False and auto["reason"] == "claim_explicit_only"
    explicit = decide_attachment("导出报告", "ok", ARTIFACTS, variant="claim")
    assert explicit["attach"] is True


def test_rival_attaches_when_reply_declares_output():
    reply = "已生成文件。\n【业务产物】/tmp/report.md"
    rival = decide_attachment("帮我调研一下", reply, ARTIFACTS, variant="rival")
    assert rival["attach"] is True and rival["reason"] == "reply_declares_output"
    assert decide_attachment("你好", "你好！", ARTIFACTS, variant="rival")["attach"] is False


def test_negative_request_never_attaches_and_evidence_files_filtered():
    assert decide_attachment("不要生成附件", "x", ARTIFACTS, variant="baseline")["attach"] is False
    only_evidence = [{"name": "evidence_extract.txt", "kind": "run_summary"}]
    assert decide_attachment("给我文件", "x", only_evidence, variant="baseline")["attach"] is False
