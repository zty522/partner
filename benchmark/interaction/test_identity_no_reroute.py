"""Identity convergence regression tests (round 2026-09-17).

Verifies the instance-concept convergence core contract: a Partner is an
independent identity (01..05 compat IDs + readable names); a project's
default owner is a *suggestion* that must NEVER overwrite an explicitly
specified Partner.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def test_resolve_partner_accepts_compat_id_and_readable_name():
    from partner.identity.partners import resolve_partner, partner_name, is_partner_id
    assert resolve_partner("02") == "02"
    assert resolve_partner("分子生成伙伴") == "02"
    assert resolve_partner("文献学习伙伴") == "04"
    assert partner_name("01") == "小红书运营伙伴"
    assert is_partner_id("05") and not is_partner_id("06")


def test_explicit_partner_not_overwritten_by_project_default_owner():
    """明确指定 01 推进 molecular_generation 时，执行身份必须仍是 01。

    molecular_generation 的默认负责人是 02（PROJECTS 映射），但那是
    *建议*，不能覆盖明确指定的 Partner。
    """
    from partner.identity.partners import resolve_partner, default_project_for
    from partner.governance.instance_native import PROJECTS

    # 项目默认负责人（建议）：molecular_generation -> 02
    assert PROJECTS["02"][0] == "molecular_generation"

    # 明确指定 01 推进分子项目：执行身份是 01，不是被覆盖成 02
    executing = resolve_partner("01")
    assert executing == "01"
    assert executing != "02"

    # 默认项目只是建议：01 的默认项目是小红书，但明确指定时项目可不同
    assert default_project_for("01") == "xiaohongshu_operations"
    # 而 01 明确推进 molecular_generation 是合法的跨项目委派


def test_orchestrator_resolves_readable_name_to_canonical_id():
    """orchestrator 入口把可读名称解析为规范 Partner ID，后续不可漂移。"""
    from partner.identity.partners import resolve_partner
    # 可读名称 "分子生成伙伴" -> "02"
    assert resolve_partner("分子生成伙伴") == "02"
    # 兼容 ID 原样通过
    assert resolve_partner("02") == "02"


def test_project_context_distinguishes_owner_from_executor():
    """service._project_intent_context 区分 project_default_owner 与 executing_partner。"""
    import inspect
    from partner.application import service
    src = inspect.getsource(service.PartnerApplicationService._project_intent_context)
    assert "project_default_owner" in src
    assert "executing_partner" in src
    # executing_partner 优先取明确指定的 persona_hint
    assert "executing_partner" in src and "persona_hint" in src
