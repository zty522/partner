"""Inline content goes through the real executor entry without executing a Flow."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.routing import classify_request
from partner.runtime import entry_decision
from partner.runtime.event_worker import EventWorker
from partner.web import turn


@pytest.mark.parametrize('request_text', [
    '写一个递归代码给我看', '给我一个 SQL 函数示例', '写一段排序伪代码，不用实际运行',
    'show an example of an iterative function',
])
def test_inline_request_is_answered_in_one_call(tmp_path, monkeypatch, request_text):
    reply = '```python\ndef double(x):\n    return x * 2\n```'
    prompts = []
    def respond(workspace, provider, prompt):
        prompts.append(prompt)
        return reply
    monkeypatch.setattr(entry_decision, '_default_chat', respond)
    job = SimpleNamespace(job_id='job_inline', request=request_text, intent_contract={'entry':'turn'}, metadata={}, attachments=[])
    worker = SimpleNamespace(root=tmp_path, _save_job=lambda job: None, _write_terminal_trace=lambda job: None)
    assert EventWorker._apply_entry_decision(worker, job)
    assert (job.status, job.flow_type, job.metadata['turn_reply']) == ('completed', 'direct_answer', reply)
    assert len(prompts) == 1 and 'Markdown' in prompts[0]


@pytest.mark.parametrize('request_text', [
    '写一个 Python 脚本并运行一下', '把代码写入 demo.py', '读取当前目录的文件给我看',
])
def test_real_work_must_still_execute(request_text):
    assert classify_request(request_text).mode == 'project_iteration'


def test_upload_requires_reading_even_for_inline_wording(tmp_path):
    result = entry_decision.decide_turn(workspace=tmp_path, text='给我一个代码示例', has_attachments=True,
        chat=lambda *args: json.dumps({'mode':'direct_answer', 'reply':'chat'}))
    assert result['mode'] == 'project_iteration'


def test_simple_example_suppresses_audit_attachments():
    rows = [{'path':name,'kind':'report_markdown'} for name in ('run_evidence.md','执行结果.md','调研结论.md')]
    assert turn._bubble_artifacts(rows, '写一个递归代码给我看') == []
    assert not turn._wants_explicit_artifact('给我一些建议')
    assert turn._wants_explicit_artifact('请导出报告')
