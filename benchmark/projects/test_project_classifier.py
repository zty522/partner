"""Tests for partner.application.project_classifier.  ADR 0099 §3."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.application.project_classifier import (
    ProjectClassifier,
    ProjectDecision,
    Kind,
)
from partner.projects.dynamic_project_registry import DynamicProjectRegistry
from partner.projects.session_context import SessionContext


@pytest.fixture()
def workspace(tmp_path):
    """A workspace with one existing project 'ompA_inhibitor'."""
    reg_path = tmp_path / "share" / "projects" / "registry.json"
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.write_text(json.dumps({
        "projects": {
            "ompA_inhibitor": {"status": "active", "owner_instance": "02",
                               "summary": "针对外膜蛋白 A 设计分子生成算法"},
        },
        "updated_at": "2026-09-12",
    }, ensure_ascii=False), encoding="utf-8")
    brief = tmp_path / "share" / "projects" / "ompA_inhibitor" / "project_brief.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "# ompA_inhibitor\n\n## Goal\n针对外膜蛋白 A 设计分子生成算法\n",
        encoding="utf-8",
    )
    return tmp_path


def _setup(workspace):
    reg = DynamicProjectRegistry(workspace_root=workspace)
    sess = SessionContext(workspace_root=workspace)
    return reg, sess


def test_l1_existing_project_hits(workspace):
    reg, sess = _setup(workspace)
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none")
    d = clf.classify(request="continue work", explicit_project_id="ompA_inhibitor")
    assert d.kind == Kind.EXISTING_PROJECT
    assert d.project_id == "ompA_inhibitor"
    assert d.source_level == "L1"
    assert d.confidence == 1.0


def test_l1_unknown_project_id_becomes_new_project_kind(workspace):
    reg, sess = _setup(workspace)
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none")
    d = clf.classify(request="some text", explicit_project_id="brand_new_x")
    assert d.kind == Kind.NEW_PROJECT_KIND
    assert d.project_hint == "brand_new_x"


def test_l2_session_context_wins_when_no_explicit(workspace):
    reg, sess = _setup(workspace)
    sess.bind("conv-xyz", "ompA_inhibitor")
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none")
    d = clf.classify(request="continue here", conversation_id="conv-xyz")
    assert d.kind == Kind.EXISTING_PROJECT
    assert d.project_id == "ompA_inhibitor"
    assert d.source_level == "L2"


def test_l3_tfidf_hits_when_session_empty(workspace):
    reg, sess = _setup(workspace)
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="tfidf")
    d = clf.classify(request="针对 OmpA 蛋白质设计靶向小分子")
    assert d.kind == Kind.EXISTING_PROJECT
    assert d.project_id == "ompA_inhibitor"
    assert d.source_level == "L3"


def test_l3_none_backend_skipped(workspace):
    """User decision 2026-09-12: Phase 2 stub is 'none'."""
    reg, sess = _setup(workspace)
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none")
    # No session, no explicit -> falls through to L4
    d = clf.classify(request="针对 OmpA 蛋白质设计靶向小分子")
    # L4 (mocked here via llm_call override below) but with no override,
    # LLM adapter is None -> _llm_classify returns (NEW_PROJECT_KIND, "")
    assert d.source_level == "L4"
    assert d.kind == Kind.NEW_PROJECT_KIND


def test_l4_llm_says_existing_with_id(workspace):
    reg, sess = _setup(workspace)

    def fake_llm(prompt):
        return json.dumps({"kind": "existing_project", "project_hint": "ompA_inhibitor"})

    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none",
                            llm_adapter=SimpleNamespace(chat=lambda **kw: fake_llm(kw["prompt"])))
    d = clf.classify(request="继续做 OmpA 项目")
    assert d.kind == Kind.EXISTING_PROJECT
    assert d.project_id == "ompA_inhibitor"
    assert d.source_level == "L4"


def test_l4_llm_says_chat_reply(workspace):
    reg, sess = _setup(workspace)

    def fake_llm(prompt):
        return json.dumps({"kind": "chat_reply", "project_hint": ""})

    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none",
                            llm_adapter=SimpleNamespace(chat=lambda **kw: fake_llm(kw["prompt"])))
    d = clf.classify(request="你好")
    assert d.kind == Kind.CHAT_REPLY
    assert d.source_level == "L4"


def test_l4_llm_says_new_project_kind(workspace):
    reg, sess = _setup(workspace)

    def fake_llm(prompt):
        return json.dumps({"kind": "new_project_kind", "project_hint": "weather_report"})

    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none",
                            llm_adapter=SimpleNamespace(chat=lambda **kw: fake_llm(kw["prompt"])))
    d = clf.classify(request="整理成都近一周的天气")
    assert d.kind == Kind.NEW_PROJECT_KIND
    assert d.project_hint == "weather_report"


def test_priority_l1_beats_l2(workspace):
    reg, sess = _setup(workspace)
    sess.bind("conv-xyz", "ompA_inhibitor")
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none")
    # explicit says new, session says existing
    d = clf.classify(request="x", conversation_id="conv-xyz",
                     explicit_project_id="another_new")
    assert d.kind == Kind.NEW_PROJECT_KIND
    assert d.source_level == "L1"


def test_llm_failure_falls_back_to_new_project_kind(workspace):
    reg, sess = _setup(workspace)
    # LLM returns garbage
    clf = ProjectClassifier(workspace_root=workspace,
                            session_context=sess, registry=reg,
                            semantic_backend="none",
                            llm_adapter=SimpleNamespace(chat=lambda **kw: "not json"))
    d = clf.classify(request="一些没头没脑的请求")
    assert d.kind == Kind.NEW_PROJECT_KIND
    assert d.source_level == "L4"
    # hint should be derived from the request
    assert d.project_hint


def test_new_project_resolution_does_not_create_before_intent_event(tmp_path):
    from partner.application.service import _resolve_classifier_decision,PartnerApplicationService
    decision=ProjectDecision(kind=Kind.NEW_PROJECT_KIND,project_hint='unreviewed_question',reason='provisional')
    result=_resolve_classifier_decision(decision,workspace_root=tmp_path,instance_id='02')
    assert result['status']=='pending_init'
    assert not list(tmp_path.rglob('project_brief.md'))
    (tmp_path/'config').mkdir();(tmp_path/'config/partner_config.json').write_text(json.dumps({'agent':{'backend':'direct'},'application':{'instance_project_binding':'new'}}))
    submitted=PartnerApplicationService(tmp_path).submit('Explain this concept',channel='local',sender_id='test',persona_hint='02',report_policy='none')
    assert submitted.accepted and not list(tmp_path.rglob('project_brief.md'))


def test_same_sender_on_two_bots_retains_separate_project_contexts(workspace):
    from partner.application import PartnerApplicationService
    (workspace/'config').mkdir();(workspace/'config/partner_config.json').write_text(json.dumps({'agent':{'backend':'direct'},'application':{'instance_project_binding':'new'}}))
    other=workspace/'share/projects/other_project/project_brief.md';other.parent.mkdir(parents=True);other.write_text('# Other project\nA different subject')
    path=workspace/'share/projects/registry.json';registry=json.loads(path.read_text());registry['projects']['other_project']={'status':'active','owner_instance':'03','summary':'Another subject'};path.write_text(json.dumps(registry))
    session=SessionContext(workspace_root=workspace);session.bind('local:02:same-user','ompA_inhibitor');session.bind('local:03:same-user','other_project')
    service=PartnerApplicationService(workspace)
    first=service.submit('Explain this term',channel='local',sender_id='same-user',persona_hint='02',report_policy='none')
    second=service.submit('Explain this term',channel='local',sender_id='same-user',persona_hint='03',report_policy='none')
    assert first.project_id=='ompA_inhibitor' and second.project_id=='other_project'
