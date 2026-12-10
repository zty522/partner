"""G5: deterministic research synthesis, citation gate and template stripping."""
from __future__ import annotations

from partner.events.research import quality


def _source(url: str, title: str, findings: list[str], **extra) -> dict:
    return {"url": url, "title": title, "source_kind": "paper",
            "deep_read": {"notes": {"findings": findings, "transferable": extra.get("transferable", [])}}}


SOURCES = [
    _source("https://example.org/a", "Paper A", [
        "history-guided trajectory collection improves mean resolution over independent sampling",
        "train-test mismatch may reduce downstream performance"]),
    _source("https://example.org/b", "Paper B", [
        "history-guided trajectory collection improves mean resolution over independent sampling",
        "the benchmark saturation hides differences between agents"]),
    _source("https://example.org/c", "Paper C", [
        "placebo and held-out controls shrink self-improvement gains",
        "audit of scaffolds finds regressions are often missed"]),
    _source("https://example.org/d", "Paper D", [
        "verification gates with rollback lower drawdown"], ),
]


def test_query_fanout_has_multiple_angles():
    queries = quality.expand_queries("research recursive self-improvement in coding agents")
    assert len(queries) >= 6
    joined = " ".join(queries).lower()
    assert "risk" in joined and "audit" in joined


def test_claims_table_marks_strong_weak_and_counter_evidence():
    table = quality.build_claims_table(SOURCES)
    assert table["source_count"] == 4
    claims = table["claims"]
    assert claims
    strong = table["strong_claims"]
    weak = table["weak_claims"]
    assert strong and weak
    assert any("history-guided" in row["claim"] and row["support_count"] >= 2 for row in strong)
    assert any("drawdown" in row["claim"] for row in weak)
    assert table["counter_evidence_claims"]
    markdown = quality.render_markdown(table)
    assert "## 要点" in markdown and "https://example.org/a" in markdown


def test_enforce_message_strips_templates_and_adds_sources():
    table = quality.build_claims_table(SOURCES)
    raw = ("工作已完成（用时 9 分 41 秒）\n\n"
           "【阶段总结】支持（settlement_class=supported）；适用范围：仅隔离样本。\n"
           "（注：本轮裁决与执行说明存在差异，差异已记入日志。）\n"
           "一句话总结：这轮完成了检索。\n"
           "本轮检索显示历史引导采集能提升效果。")
    out = quality.enforce_message(raw, table)
    assert "【阶段总结】" not in out
    assert "settlement_class" not in out
    assert "本轮裁决与执行说明存在差异" not in out
    assert "一句话总结" not in out
    assert "## 来源" in out or "来源：" in out
    assert out.count("https://example.org/") >= 3
    assert "history-guided" in out or "历史引导" in out
    # idempotent (second pass does not duplicate source blocks endlessly)
    again = quality.enforce_message(out, table)
    assert again.count("## 来源") <= 1


def test_enforce_message_noop_without_synthesis():
    assert quality.enforce_message("普通回答。", {}) == "普通回答。"


def test_synthesis_handler_and_table_lookup():
    params = {"flow_outputs": {"source_retrieve": {"semantic_output": {
        "sources": SOURCES,
        "synthesis": quality.build_claims_table(SOURCES)}}}}
    assert quality.table_from_outputs(params["flow_outputs"]) is not None
    value = quality.synthesize_research(None, {"flow_outputs": {"source_retrieve": {
        "semantic_output": {"sources": SOURCES}}}})
    assert value["ok"] is True
    assert value["semantic_output"]["source_count"] == 4
    assert "强证据" in value["summary"]
