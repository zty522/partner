"""Sprint 37 第四步: project_brief guardrails extracted for the planner."""
import json
from pathlib import Path

from partner.governance.project_cognition import load_project_brief_guardrails


def test_extracts_guardrail_sections(tmp_path):
    root = tmp_path / "ws"
    brief_dir = root / "share/projects" / "demo"
    brief_dir.mkdir(parents=True)
    (brief_dir / "project_brief.md").write_text(
        "## 项目目标\n做X\n\n"
        "## 已证明不行的路线\n- 重复 QED/SA 排序没用\n- 把相关性写成药效因果是假进展\n\n"
        "## 当前最佳结果\nRMSE 0.05\n\n"
        "## 下一步最小动作\n找更大的带实验 pK 外部测试\n\n"
        "## 禁止跑偏方向\n不做逐行随机拆分\n", encoding="utf-8")
    out = load_project_brief_guardrails(root, "demo")
    assert "已证明不行的路线" in out
    assert "重复 QED/SA 排序没用" in out
    assert "下一步最小动作" in out
    assert "找更大的带实验 pK 外部测试" in out
    assert "禁止跑偏方向" in out
    assert "不做逐行随机拆分" in out
    # 非 guardrail 章节不进入
    assert "当前最佳结果" not in out


def test_missing_brief_returns_empty(tmp_path):
    assert load_project_brief_guardrails(tmp_path / "ws", "absent") == ""


def test_real_molecular_generation_brief(tmp_path):
    # 用真实 brief 内容验证（只测解析逻辑，不依赖真实 workspace）
    root = tmp_path / "ws"
    brief_dir = root / "share/projects" / "molecular_generation"
    brief_dir.mkdir(parents=True)
    real = open("~/partner_workspace/share/projects/molecular_generation/project_brief.md",
                encoding="utf-8").read()
    (brief_dir / "project_brief.md").write_text(real, encoding="utf-8")
    out = load_project_brief_guardrails(root, "molecular_generation")
    assert "重复 QED/SA 头部排序" in out
    assert "逐行随机拆分" in out
    assert "带实验 pK" in out
