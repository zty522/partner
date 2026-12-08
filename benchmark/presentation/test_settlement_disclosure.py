"""v8 断点D：总结消息强制披露 settlement/verify 结果。

r7 job_da24b9c1d5184b5a 最终消息"调研报告已完成…生成了完整的中文PDF报告"
漏报 verify falsified（settlement outcome=falsified）。本测试验证 message_compose
在业务被否决时：
1. prompt 注入【本轮业务结果·必须如实报告】；
2. 写作要求包含第 6 条"失败如实说"；
3. 业务通过验收时注入正常汇报提示。
"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _ctx(tmp_path, job_id='job_settle'):
    work = tmp_path / 'work'
    work.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(workspace=str(tmp_path), working_dir=str(work),
                           job_id=job_id, instance_id='01', project_id='p',
                           sender_id='user_zll', channel='qq')


def _run_compose(tmp_path, flow_outputs, captured):
    from partner.events import presentation

    def fake_model(ctx_, **kw):
        captured['prompt'] = kw.get('prompt', '')
        captured['purpose'] = kw.get('purpose')
        return '这轮的改动还没通过验收，被卡在验证环节；报告已经生成了。', {'total_tokens': 2}
    monkeypatch = patch.object(presentation, 'call_model', fake_model)
    monkeypatch.start()
    try:
        params = {'flow_id': 'project_iteration', 'node_id': 'compose',
                  'flow_outputs': flow_outputs}
        result = presentation.message_compose(_ctx(tmp_path), params)
    finally:
        monkeypatch.stop()
    return result


def test_message_compose_injects_falsified_settlement_disclosure(tmp_path):
    captured = {}
    flow_outputs = {
        'core_settlement': {'semantic_output': {
            'settlement': {'outcome': 'falsified',
                           'reason': 'project action produced no verified business delta'}}},
        'verify': {'semantic_output': {
            'verdict_report': {'fail_layer': 'execution',
                               'missing_evidence': ['execute 未声明可验证产物路径或业务增量']}}},
    }
    result = _run_compose(tmp_path, flow_outputs, captured)
    assert result['ok'] is True
    prompt = captured['prompt']
    assert '【本轮业务结果·必须如实报告】' in prompt
    assert '结算判定=falsified' in prompt
    assert '未过层=execution' in prompt
    assert '原因=execute 未声明可验证产物路径或业务增量' in prompt
    assert '这轮的实质改动没有被验收认可' in prompt
    assert '6. 失败如实说' in prompt


def test_message_compose_injects_verified_settlement_note(tmp_path):
    captured = {}
    flow_outputs = {
        'core_settlement': {'semantic_output': {
            'settlement': {'outcome': 'verified',
                           'reason': 'execution_verified with business delta'}}},
        'verify': {'semantic_output': {
            'verdict_report': {'fail_layer': '', 'missing_evidence': []}}},
    }
    result = _run_compose(tmp_path, flow_outputs, captured)
    assert result['ok'] is True
    prompt = captured['prompt']
    assert '【本轮业务结果·必须如实报告】' in prompt
    assert '结算判定=verified' in prompt
    assert '本轮业务通过验收' in prompt
