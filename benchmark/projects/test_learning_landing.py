"""v8 断点B：主动学习落地投递（transfer_mapping 内建投递 + route_next 去重）。

r7 job_da24b9c1d5184b5a / job_ffe9065fb08a4fb9 的 active_learning 流止于
transfer_mapping 后直接回父流程（2.2.0 flow 的 handoff→report→send→remember→
promote→route_next 落地链被软编排裁剪），冻结候选无人消费。本测试验证：
1. adoptable=True 时 transfer_mapping 写 learning_handoff.json 并投递下游 job；
2. route_next 检测到已投递则不重复 submit。
"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _ctx(root, job_id='job_learn'):
    work = root / 'work'
    work.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(workspace=str(root), working_dir=str(work),
                           job_id=job_id, instance_id='01', project_id='p',
                           sender_id='user_zll', channel='qq')


def _transfer_output():
    return {
        'ok': True, 'status': 'completed',
        'semantic_output': {
            'transfer_map': [
                {'from_source': 'arxiv.org/abs/2303.11366',
                 'target_component': 'partner/events/project.py',
                 'action': 'execute 前注入 outcome_verify 判据',
                 'expected_effect': '业务产物被 verify 认可',
                 'evidence_requirement': 'artifact_checks sha256 一致'}
            ],
            'adoptable': True,
            'landing_submitted': True,
            'landing_job_id': 'job_landing_001',
            'landing_note': '已投递下游 job job_landing_001',
        },
    }


def test_transfer_mapping_builds_landing_and_submits_downstream(tmp_path, monkeypatch):
    from partner.events import active_learning

    ctx = _ctx(tmp_path, 'job_learn')
    cards = [{'source': 'arxiv.org/abs/2303.11366',
              'idea': '把验证判据前置给执行模型',
              'reuse_plan': '在 project.execute 提示词注入验收条件',
              'borrowable': True}]

    captured = {}
    def fake_model(ctx_, **kw):
        captured['purpose'] = kw.get('purpose')
        return ('{"transfer_map":[{"from_source":"arxiv.org/abs/2303.11366",'
                '"target_component":"partner/events/project.py",'
                '"action":"execute 前注入 outcome_verify 判据",'
                '"expected_effect":"业务产物被 verify 认可",'
                '"evidence_requirement":"artifact_checks sha256 一致"}],'
                '"adoptable":true}'), {'total_tokens': 3}
    monkeypatch.setattr(active_learning, 'call_model', fake_model)

    submitted = []
    def fake_submit(payload, workspace):
        submitted.append({'message': payload.message,
                          'execution_constraints': payload.execution_constraints,
                          'project_id': payload.project_id})
        return {'job_id': 'job_landing_001'}
    monkeypatch.setattr('partner.application.submit_client.submit', fake_submit)

    params = {'flow_id': 'learning_improvement_cycle', 'node_id': 'transfer_mapping',
              'flow_outputs': {'read': {'semantic_output': {'borrowable_cards': cards}}}}
    result = active_learning.transfer_mapping(ctx, params)

    assert result['ok'] is True
    sem = result['semantic_output']
    assert sem['adoptable'] is True
    assert sem['landing_submitted'] is True
    assert sem['landing_job_id'] == 'job_landing_001'
    handoff_path = tmp_path / 'state/event_runtime/work/job_learn/learning_handoff.json'
    assert handoff_path.is_file()
    handoff = json.loads(handoff_path.read_text(encoding='utf-8'))
    assert handoff['ready'] is True
    assert handoff['candidate']['event_type'] == 'project.action_execute'
    assert len(submitted) == 1
    assert submitted[0]['execution_constraints']['workstream_type'] == 'project_iteration'
    assert submitted[0]['execution_constraints']['learning_handoff_refs'][0] == str(handoff_path)


def test_route_next_does_not_resubmit_when_transfer_mapping_already_landed(tmp_path, monkeypatch):
    from partner.events import active_learning

    ctx = _ctx(tmp_path, 'job_learn2')
    submitted = []
    def fake_submit(payload, workspace):
        submitted.append(payload)
        return {'job_id': 'job_landing_002'}
    monkeypatch.setattr('partner.application.submit_client.submit', fake_submit)

    params = {'flow_id': 'learning_improvement_cycle', 'node_id': 'route',
              'flow_outputs': {
                  'transfer_mapping': {'semantic_output': {
                      'landing_submitted': True,
                      'landing_job_id': 'job_landing_002',
                  }},
                  'handoff': {'semantic_output': {
                      'ready': True, 'status': 'candidate_frozen',
                      'candidate': {'event_type': 'project.action_execute',
                                    'hypothesis': '注入判据'},
                  }},
              }}
    result = active_learning.route_next(ctx, params)

    assert result['ok'] is True
    sem = result['semantic_output']
    assert sem['primary_route'] == 'continue_project_with_handoff'
    assert sem['downstream_job_submitted'] is True
    assert sem['downstream_job_id'] == 'job_landing_002'
    assert sem['landed_by'] == 'transfer_mapping'
    assert len(submitted) == 0  # 关键：不重复投递
