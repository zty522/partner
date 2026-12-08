# -*- coding: utf-8 -*-
"""机制图契约测试：LLM 只给环节+关系，渲染与布局必须确定性可复现。"""
from pathlib import Path

import pytest
from PIL import Image

from partner.presentation.figure_plan import validate
from partner.presentation.figures import KINDS, render, verify_asset


def _source(tmp_path):
    p = tmp_path / "outline.md"
    p.write_text("# 机制\n两阶段：先检索实体知识，再融合文档与知识做预测。\n", encoding="utf-8")
    return p


def _plan(src):
    return {
        "id": "F01", "kind": "mechanism_diagram", "source_refs": [str(src)],
        "nodes": [
            {"id": "n1", "label": "短文本输入", "group": "输入"},
            {"id": "n2", "label": "Wikipedia 实体检索", "group": "检索"},
            {"id": "n3", "label": "双路注意力融合", "group": "融合"},
            {"id": "n4", "label": "多标签预测", "group": "输出"},
        ],
        "edges": [
            {"from": "n1", "to": "n2", "label": "查询实体"},
            {"from": "n2", "to": "n3", "label": "知识表示"},
            {"from": "n1", "to": "n3", "label": "文档表示"},
            {"from": "n3", "to": "n4", "label": "标签分数"},
        ],
        "groups": ["输入", "检索", "融合", "输出"],
        "title": "KeNet 机制流程",
        "caption": "展示检索-融合-预测三阶段的四个环节与四条关系",
        "why": "文字难一次讲清知识如何参与预测",
        "required": False,
    }


def test_kind_is_registered():
    assert "mechanism_diagram" in KINDS
    assert "nodes" in KINDS["mechanism_diagram"]


def test_validate_accepts_real_plan(tmp_path):
    src = _source(tmp_path)
    normalized, errors = validate([_plan(src)], [{"evidence_id": "E01", "path": str(src), "exists": True}])
    assert errors == []
    assert normalized[0]["kind"] == "mechanism_diagram"
    assert len(normalized[0]["nodes"]) == 4


def test_validate_rejects_dangling_edge(tmp_path):
    src = _source(tmp_path)
    plan = _plan(src)
    plan["edges"][0]["to"] = "n9"
    _, errors = validate([plan], [{"evidence_id": "E01", "path": str(src), "exists": True}])
    assert any("edge endpoints must be existing node ids" in e for e in errors)


def test_validate_rejects_too_many_nodes(tmp_path):
    src = _source(tmp_path)
    plan = _plan(src)
    plan["nodes"] = [{"id": f"n{i}", "label": f"环节{i}", "group": "流程"} for i in range(1, 14)]
    _, errors = validate([plan], [{"evidence_id": "E01", "path": str(src), "exists": True}])
    assert any("3–12 nodes" in e for e in errors)


def test_validate_rejects_long_label(tmp_path):
    src = _source(tmp_path)
    plan = _plan(src)
    plan["nodes"][0]["label"] = "这是一个明显超过二十个字符上限的环节名称需要被拒绝"
    _, errors = validate([plan], [{"evidence_id": "E01", "path": str(src), "exists": True}])
    assert any("max 20 chars" in e for e in errors)


def test_render_produces_verified_png(tmp_path):
    src = _source(tmp_path)
    plan = _plan(src)
    out = tmp_path / "figures"
    asset = render(plan, out, [str(src)])
    assert Path(asset["path"]).is_file()
    assert asset["measured"]["nodes"] == 4
    assert asset["measured"]["schematic"] is True
    verify_asset(asset)
    with Image.open(asset["path"]) as im:
        assert min(im.size) >= 240


def test_render_is_reproducible(tmp_path):
    src = _source(tmp_path)
    first = render(_plan(src), tmp_path / "a", [str(src)])
    second = render(_plan(src), tmp_path / "b", [str(src)])
    assert first["sha256"] == second["sha256"]
