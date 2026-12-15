"""cf-gate T7 claim A: don't append a contradictory no-artifact notice."""
from __future__ import annotations

from partner.web.turn import compose_work_text


def _result(summary, artifacts=None):
    return {"kind": "work", "status": "completed", "elapsed_seconds": 12.0,
            "summary": summary, "artifacts": artifacts or []}


def test_declared_output_does_not_get_contradictory_notice():
    text = compose_work_text(_result("已完成。\n【产出】已生成数据文件\n【真实发现】根目录有 5 项。"))
    assert "本次运行没有登记产物" not in text
    assert "根目录有 5 项" in text


def test_file_creation_claim_does_not_get_contradictory_notice():
    text = compose_work_text(_result("已创建并回读 night_t4_20261215.md，共三行。"))
    assert "本次运行没有登记产物" not in text


def test_no_output_claim_keeps_honest_notice():
    text = compose_work_text(_result("未获得可验证的业务数据，不计为推进"))
    assert "本次运行没有登记产物" in text


def test_artifacts_render_links_instead_of_notice():
    text = compose_work_text(_result("已生成结果。", [{"name": "out.json", "download_url": "/api/artifacts/x"}]))
    assert "本次运行没有登记产物" not in text
    assert "产物：" in text
