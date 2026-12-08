import json
from types import SimpleNamespace

import pytest

from partner.events import autonomous_evolution as evolution


def design_value():
    return {'no_change': True, 'target_files': [],
            'verification_files': ['partner/events/presentation.py'],
            'expectations': [{'kind': 'non_regression', 'test_name': 'test_actual_behavior'}]}


def test_design_rejects_valid_prefix_with_fields_outside_object():
    # Actual failure pattern: a stray brace ends the object before the fields.
    raw = '{"no_change":true}, "verification_files":["partner/events/presentation.py"]}'
    with pytest.raises(ValueError):
        evolution.parse_design(raw)


def test_design_accepts_complete_fenced_object_and_keeps_verification():
    value = design_value()
    assert evolution.parse_design('```json\n'+json.dumps(value)+'\n```') == value


@pytest.mark.parametrize('change', [
    {'verification_files': []}, {'verification_files': ['benchmark/test_missing.py']},
    {'expectations': []}, {'no_change': 'false'},
    {'expectations': [{'kind': 'repair', 'test_name': 'test_actual_behavior'}]},
])
def test_design_does_not_relax_no_change_contract(change):
    with pytest.raises((ValueError, TypeError)):
        evolution.parse_design(json.dumps({**design_value(), **change}))


def test_malformed_design_repair_receives_original_and_no_duplicate_inventory(tmp_path, monkeypatch):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='j')
    malformed = '{"no_change":true}, "verification_files":["partner/events/presentation.py"]}'
    calls = []
    def model(ctx, *, purpose, prompt):
        calls.append((purpose, prompt))
        return (malformed if len(calls) == 1 else json.dumps(design_value()), {'total_tokens': 4})
    monkeypatch.setattr(evolution, 'call_model', model)
    result = evolution.ask(ctx, {'node_id': 'design'}, 'design',
        {'inventory': 'unrelated-source'*10000,
         'permitted_existing_source_paths': ['partner/events/presentation.py']})
    assert result['ok']
    assert result['token_usage']['total_tokens'] == 8
    assert malformed in calls[1][1]
    assert 'unrelated-source' not in calls[1][1]
    assert json.loads((evolution.directory(ctx)/'design.json').read_text()) == design_value()


def test_probe_uses_selected_issue_not_old_broad_read_plan(tmp_path, monkeypatch):
    repo = tmp_path/'repo'
    p = repo/'partner/example.py'; p.parent.mkdir(parents=True)
    p.write_text('def selected():\n    return 1\ndef unrelated():\n    return 2\n')
    monkeypatch.setattr(evolution.experiment, 'REPO', repo)
    ctx = SimpleNamespace(workspace=str(tmp_path/'ws'), job_id='j')
    root = evolution.directory(ctx); root.mkdir(parents=True)
    for name, value in {
        'sources': {'files': {'partner/example.py': {'source': 'initial'}}},
        'read_plan': {'read': 'partner/example.py selected unrelated'},
        'counter': {'selected_issue': {'source': 'partner/example.py selected'}},
    }.items():
        (root/(name+'.json')).write_text(json.dumps(value))
    probe = evolution.probe_target_sources(ctx)
    assert [x['function'] for x in probe['files']['partner/example.py']['functions']] == ['selected']


def test_audit_context_exposes_actual_evolution_successor_and_snapshot_boundary():
    contract = evolution.runtime_contract()
    nodes = contract['project_cycle_definition']['nodes']
    trigger = next(n for n in nodes if n['event_type'] == 'cycle.evolution_request')
    assert any(trigger['node_id'] in n['depends_on'] for n in nodes)
    assert 'BEFORE' in contract['snapshot_boundary']
    assert 'ceiling' in contract['budget_semantics']


def test_report_repair_receives_same_measured_figure_as_verifier(tmp_path, monkeypatch):
    from partner.events import presentation
    path = tmp_path/'draft.md'
    path.write_text('# 结果\n第一轮合计487。\n[[figure:F01]]')
    figure = {'id':'F01', 'path':str(tmp_path/'figure.png'),
              'caption':'第二轮', 'measured':{'count':4, 'mean':635.5},
              'sources':[{'path':str(tmp_path/'round_two.json')}]}
    prompts = []
    def model(ctx, *, purpose, prompt):
        prompts.append((purpose, prompt))
        if purpose == 'report_claim_repair':
            assert '635.5' in prompt and 'round_two.json' in prompt
            return '# 结果\n第二轮合计2542。\n[[figure:F01]]', {}
        accepted = '第二轮合计2542' in prompt
        return json.dumps({'accepted':accepted, 'unsupported_claims':[] if accepted else ['轮次错误'],
                           'required_edits':[] if accepted else ['依据图表改正轮次']}), {}
    monkeypatch.setattr(presentation, 'call_model', model)
    out = presentation.claim_verify(SimpleNamespace(working_dir=str(tmp_path)), {'flow_outputs':{
        'draft':{'path':str(path),'content':path.read_text()},
        'sources':{}, 'visuals':{'semantic_output':{'images':[figure]}}}})
    assert out['ok'] and '第二轮合计2542' in out['content']
    assert [p[0] for p in prompts] == ['report_claim_verify', 'report_claim_repair', 'report_claim_verify']


def test_pdf_embeds_valid_inline_marker_next_to_prose(tmp_path):
    from PIL import Image
    from partner.events.presentation import pdf_render, pdf_quality_review
    picture = tmp_path/'figure.png'
    Image.new('RGB', (40, 30), 'blue').save(picture)
    source = tmp_path/'report.md'
    source.write_text('# Report\nBefore [[figure:F01]] after.\n' + 'Actual measured evidence. '*10)
    outputs = {'visuals':{'semantic_output':{'images':[
        {'id':'F01','path':str(picture),'caption':'Measured evidence'}]}}}
    rendered = pdf_render(None, {'source_path':str(source), 'flow_outputs':outputs})
    assert rendered['ok']
    quality = pdf_quality_review(None, {'previous':rendered, 'flow_outputs':outputs})
    assert quality['ok'] and quality['semantic_output']['image_count'] == 1


@pytest.mark.parametrize('heading', ['## 证据附录', '证据附录：完整文件哈希'])
def test_appendix_hash_is_allowed_but_body_hash_still_rejected(heading):
    from partner.presentation.document import readability_errors
    digest = 'a3b447258963be397248e2a7a791a2e370493628164665abf64af8c424918f55'
    assert not readability_errors('# 结果\n已核验文件。\n'+heading+'\n'+digest)
    assert readability_errors('# 结果\n'+digest+'\n'+heading+'\n来源')
