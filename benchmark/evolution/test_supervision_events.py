# -*- coding: utf-8 -*-
"""Supervision event pool: interface contract, full-text snapshot semantics,
gap synthesis, expectations update and objective plan output shapes."""
import json
from pathlib import Path

import pytest

EXPECTATIONS = """version: 3
updated_at: 2026-10-08
dimensions:
  message_readability:
    title: 消息用户可读性
    checks:
      - id: M1
        expectation: "消息说明本轮实际做了什么：查了什么资料、资料讲了什么、做了什么实验或步骤。"
      - id: M2
        expectation: "消息不使用内部机制词。"
  pdf_readability:
    title: PDF 报告用户可读性
    checks:
      - id: P1
        expectation: "无证据索引、无 [E编号] 内联引用。"
"""


class _FakeCtx:
    def __init__(self, workspace, job_id="parent_job"):
        self.workspace = str(workspace)
        self.job_id = job_id
        self.working_dir = str(workspace)


@pytest.fixture()
def expectations_file(tmp_path):
    p = tmp_path / "expectations.md"
    p.write_text(EXPECTATIONS, encoding="utf-8")
    return p


def test_expectations_load_contract(tmp_path, expectations_file):
    from partner.events.supervision import expectations_load
    out = expectations_load(_FakeCtx(tmp_path), {"expectations_path": str(expectations_file)})
    assert out["ok"] is True
    sem = out["semantic_output"]
    assert sem["version"] == "3"
    assert "message_readability" in sem["dimensions"]
    assert sem["dimensions"]["message_readability"]["checks"][0]["id"] == "M1"


def test_snapshot_skips_without_artifacts(tmp_path, expectations_file):
    from partner.events.supervision import snapshot
    out = snapshot(_FakeCtx(tmp_path), {"target": "messages",
                                        "expectations_path": str(expectations_file)})
    assert out["ok"] is True
    assert out["semantic_output"]["status"] == "skipped"


def test_snapshot_calls_llm_and_persists(tmp_path, expectations_file, monkeypatch):
    from partner.events import supervision
    def fake_model(ctx, purpose="", prompt="", **kw):
        return ('{"verdicts": [{"dimension":"message_readability","check_id":"M1","ok":true,'
                '"evidence":"本轮阅读了 X 文献","note":"ok"}], '
                '"uncovered_aspects":["缺少下一步说明"], "overall":"基本达标"}'), \
               {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    monkeypatch.setattr(supervision, "call_model", fake_model)
    msg = tmp_path / "notification.01.sent"
    msg.write_text("本轮阅读了 X 文献，核心思想是 YY，下一步准备在 ZZ 上借鉴。", encoding="utf-8")
    out = supervision.snapshot(_FakeCtx(tmp_path), {"target": "messages", "round": "R1",
                                                   "expectations_path": str(expectations_file),
                                                   "messages": [str(msg)]})
    assert out["ok"] is True
    sem = out["semantic_output"]
    assert sem["verdicts"][0]["check_id"] == "M1"
    assert sem["uncovered_aspects"] == ["缺少下一步说明"]
    snap = json.loads((tmp_path / "state/supervision/parent_job/snapshots/messages_R1.json").read_text("utf-8"))
    assert snap["target"] == "messages"


def test_synthesize_aggregates_gaps(tmp_path, expectations_file, monkeypatch):
    from partner.events import supervision
    def fake_model(ctx, purpose="", prompt="", **kw):
        return ('{"verdicts": [{"dimension":"pdf_readability","check_id":"P1","ok":false,'
                '"evidence":"含 $$E01$$","note":"残留证据索引"}, '
                '{"dimension":"message_readability","check_id":"M2","ok":true,"evidence":"无机制词","note":""}],'
                '"uncovered_aspects":[], "overall":"PDF 不达标"}'), {"total_tokens": 10}
    monkeypatch.setattr(supervision, "call_model", fake_model)
    pdf = tmp_path / "report.pdf.txt"
    pdf.write_text("报告正文含 $$E01$$ 引用", encoding="utf-8")
    supervision.snapshot(_FakeCtx(tmp_path), {"target": "pdf", "round": "R1",
                                              "expectations_path": str(expectations_file),
                                              "pdfs": [str(pdf)]})
    out = supervision.synthesize(_FakeCtx(tmp_path), {})
    assert out["ok"] is True
    sem = out["semantic_output"]
    assert sem["has_gaps"] is True
    assert "pdf_readability" in sem["gaps_by_dimension"]
    assert sem["gaps_by_dimension"]["pdf_readability"][0]["check_id"] == "P1"


def test_objective_plan_shape(tmp_path, expectations_file, monkeypatch):
    from partner.events import supervision
    def fake_model(ctx, purpose="", prompt="", **kw):
        if purpose.startswith("supervise_snapshot"):
            return ('{"verdicts": [{"dimension":"pdf_readability","check_id":"P1","ok":false,'
                    '"evidence":"含 $$E01$$","note":"残留证据索引"}],'
                    '"uncovered_aspects":[], "overall":"PDF 不达标"}'), {"total_tokens": 10}
        plan = ('{"goal":"PDF 面向用户","plan":[{"priority":1,"action":"过滤证据索引",'
                '"target_files":["partner/events/presentation.py"],"verification":"单测+回归",'
                '"expected_effect":"PDF 无 E 编号"}],"route_note":"修复范式"}')
        return plan, {"total_tokens": 10}
    monkeypatch.setattr(supervision, "call_model", fake_model)
    pdf = tmp_path / "report.pdf.txt"
    pdf.write_text("报告正文含 $$E01$$ 引用", encoding="utf-8")
    supervision.snapshot(_FakeCtx(tmp_path), {"target": "pdf", "round": "R1",
                                              "expectations_path": str(expectations_file),
                                              "pdfs": [str(pdf)]})
    out = supervision.objective_plan(_FakeCtx(tmp_path), {"current_state": "PDF 含证据索引"})
    assert out["ok"] is True
    sem = out["semantic_output"]
    assert sem["plan"][0]["target_files"] == ["partner/events/presentation.py"]
    assert (tmp_path / "state/supervision/parent_job/objective_plan.json").exists()


def test_expectations_update_requires_uncovered(tmp_path, expectations_file):
    from partner.events.supervision import expectations_update
    out = expectations_update(_FakeCtx(tmp_path), {"expectations_path": str(expectations_file)})
    assert out["ok"] is True
    assert out["semantic_output"]["applied"] is False


def test_route_plan_dispatch_stop_without_gaps(tmp_path, expectations_file, monkeypatch):
    from partner.events.supervision import route_plan, route_dispatch
    out = route_plan(_FakeCtx(tmp_path), {"expectations_path": str(expectations_file)})
    assert out["ok"] is True
    # no snapshots -> no gaps -> LLM route should be stop/inline (persist shape still valid)
    assert (tmp_path / "state/supervision/parent_job/route_plan.json").exists()
    dispatched = route_dispatch(_FakeCtx(tmp_path), {})
    assert dispatched["ok"] is True
    assert dispatched["semantic_output"]["decision"] in {"stop", "inline_fix", "supervise_cycle"}


def test_route_dispatch_with_supervise_cycle(tmp_path):
    from partner.events.supervision import route_dispatch
    import json as _json
    folder = tmp_path / "state/supervision/parent_job"
    folder.mkdir(parents=True)
    (folder / "route_plan.json").write_text(_json.dumps(
        {"goal": "g", "route": {"hop": "supervise_cycle", "flow": "supervision_cycle", "reason": "deep audit"},
         "plan": []}), encoding="utf-8")
    out = route_dispatch(_FakeCtx(tmp_path), {"evidence_refs": ["x"]})
    assert out["semantic_output"]["decision"] == "supervise_cycle"
    assert out["semantic_output"]["cycle_child"]["flow"] == "supervision_cycle"


def test_issue_select_with_gap(tmp_path, expectations_file, monkeypatch):
    from partner.events import supervision
    def fake_model(ctx, purpose="", prompt="", **kw):
        if purpose.startswith("supervise_snapshot"):
            return ('{"verdicts": [{"dimension":"message_readability","check_id":"M1","ok":false,'
                    '"evidence":"消息未说明做了什么","note":"空话"}],'
                    '"uncovered_aspects":[], "overall":"消息不达标"}'), {"total_tokens": 10}
        if purpose.startswith("supervise_issue_select"):
            return ('{"selected_issue": {"id":"SUPERVISE:message_readability:M1","verdict":"supported",'
                    '"evidence":"消息未说明做了什么","cause":"模板空话","dimension":"message_readability",'
                    '"check_id":"M1","recommendation":"改进 emit_progress"}}'), {"total_tokens": 10}
        return '{"route":{"hop":"inline_fix","flow":null,"reason":"r"},"goal":"g","plan":[]}', {"total_tokens": 10}
    monkeypatch.setattr(supervision, "call_model", fake_model)
    msg = tmp_path / "notification.01.sent"
    msg.write_text("已完成相关数据文件记录。", encoding="utf-8")
    supervision.snapshot(_FakeCtx(tmp_path), {"target": "messages", "round": "R1",
                                              "expectations_path": str(expectations_file),
                                              "messages": [str(msg)]})
    out = supervision.issue_select(_FakeCtx(tmp_path), {})
    assert out["ok"] is True
    sel = out["semantic_output"]["selected_issue"]
    assert sel["id"].startswith("SUPERVISE:")
    assert sel["check_id"] == "M1"
