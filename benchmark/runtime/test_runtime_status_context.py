import json
from types import SimpleNamespace
from partner.runtime.status_context import runtime_status


def test_status_uses_real_matching_receipts_and_excludes_query_plans(tmp_path):
    jobs=tmp_path/'state/application/jobs';jobs.mkdir(parents=True)
    flows=tmp_path/'state/event_flows';flows.mkdir(parents=True)
    for jid,project,instance,outputs in [
        ('actual','dynamic-project','03',{'execute':{'summary':'actual result'}}),
        ('other-project','legacy','03',{'execute':{'summary':'wrong'}}),
        ('other-instance','dynamic-project','02',{'execute':{'summary':'wrong'}}),
        ('query','dynamic-project','03',{'select':{'summary':'plan only'}})]:
        (jobs/f'{jid}.json').write_text(json.dumps({'job_id':jid,'project_id':project,'intake_instance_id':instance,'flow_type':'project_iteration','flow_id':jid,'created_at':'2026','status':'completed'}))
        (flows/f'{jid}.json').write_text(json.dumps({'node_outputs':outputs}))
    ctx=SimpleNamespace(workspace=tmp_path,project_id='dynamic-project',instance_id='03',job_id='new')
    from partner.index.job_repository import init
    for path in jobs.glob('*.json'):
        init(tmp_path).upsert_from_record(json.loads(path.read_text()))
    result=runtime_status(ctx,{})
    assert [r['job_id'] for r in result['jobs']]==['actual']
    assert result['jobs'][0]['execution_summary']=='actual result'
    (jobs/'new.json').write_text(json.dumps({'job_id':'new','intake_instance_id':'03'}))
    ctx.instance_id='shared-2'
    assert [r['job_id'] for r in runtime_status(ctx,{})['jobs']]==['actual']


def test_status_preserves_partial_draft_when_flow_pauses_before_verification(tmp_path):
    jobs=tmp_path/'state/application/jobs';jobs.mkdir(parents=True)
    flows=tmp_path/'state/event_flows';flows.mkdir(parents=True)
    (jobs/'partial.json').write_text(json.dumps({'job_id':'partial','project_id':'p','intake_instance_id':'03','flow_type':'project_iteration','flow_id':'f','status':'paused','created_at':'2026'}))
    (flows/'f.json').write_text(json.dumps({'node_outputs':{'select':{'summary':'planned'}}}))
    work=tmp_path/'state/event_runtime/work/partial/f';(work/'.execution').mkdir(parents=True)
    (work/'.execution/checkpoint.json').write_text(json.dumps({'state':'budget_exhausted','commands':[{'exit_code':0}]}))
    (work/'proposal.md').write_text('# Actual draft\nNeeds verification.')
    from partner.index.job_repository import init
    from partner.index.resource_catalog import ResourceCatalog
    init(tmp_path).upsert_from_record(json.loads((jobs/'partial.json').read_text()))
    ResourceCatalog(tmp_path).register(work/'proposal.md','artifact','partial')
    result=runtime_status(SimpleNamespace(workspace=tmp_path,project_id='p',instance_id='03',job_id='query'),{})
    row=result['jobs'][0]
    assert row['status']=='paused' and row['partial_execution']['command_count']==1
    assert row['actual_partial_files'][0]['excerpt'].startswith('# Actual draft')
