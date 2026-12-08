import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.application.models import JobRecord
from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
from partner.event_flows import build_flow_registry
from partner.runtime.cycle_children import start_child, merge_child
from partner.runtime import evolution_experiment as experiment
from partner.runtime.matched_execution import isolate, execute, compare


def test_intent_repairs_plan_in_route_without_guessing_dispatch(tmp_path, monkeypatch):
    from partner.events import interaction
    monkeypatch.setattr('partner.runtime.status_context.runtime_status', lambda *a: {})
    responses = iter([{'route': ['round one', 'round two']},
                      {'route': 'project_iteration', 'dispatch_target': 'partner_explore'}])
    prompts = []
    def model(ctx, **kwargs):
        prompts.append(kwargs['prompt'])
        return json.dumps(next(responses)), {'total_tokens': 10}
    monkeypatch.setattr(interaction, 'call_model', model)
    out = interaction.intent_synthesize(SimpleNamespace(workspace=str(tmp_path)), {'request': '执行两轮'})
    assert out['semantic_output']['route'] == 'project_iteration'
    assert out['model_calls'] == 2 and out['token_usage']['total_tokens'] == 20
    assert '错误输出=' in prompts[-1]


def test_explicit_cycle_submission_preserves_constraints(tmp_path, monkeypatch):
    from partner.application.service import PartnerApplicationService
    from partner.events import interaction
    def intent(ctx, params):
        return {'semantic_output': {'route': 'project_iteration',
                'dispatch_target': 'partner_explore', 'warm_reply': '收到'}}
    for name in ('intent_observe', 'intent_counter_read', 'intent_synthesize'):
        monkeypatch.setattr(interaction, name, intent)
    service = PartnerApplicationService(tmp_path)
    submission = service.submit('执行两轮并自进化', channel='local', sender_id='test',
        persona_hint='03', execution_constraints={'evolution_cycle': True,
        'evolution_apply': True, 'max_rounds': 2, 'action_seconds': 300})
    assert submission.accepted, submission.message
    row = json.loads((service.jobs_dir / (submission.job_id + '.json')).read_text())
    assert row['flow_type'] == 'project_cycle'
    assert row['intent_contract']['execution_constraints']['action_seconds'] == 300


def test_child_is_owned_resumable_and_preserves_failed_evidence(tmp_path):
    store=EventFlowStore(tmp_path); controller=EventFlowController(store)
    flows=build_flow_registry();catalog=build_catalog()
    worker=SimpleNamespace(root=tmp_path,store=store,controller=controller,flows=flows)
    parent=controller.start(flows.get('project_cycle', version='2.0.0'),catalog_version=catalog.version,
        task_id='j',project_id='p',instance_id='02')
    parent.node_outputs['round_one']={'ok':True}
    job=JobRecord(job_id='j',project_id='p',assigned_instance='02')
    start_child(worker,job,parent,{'cycle_child':{'flow':'project_cycle_round','owner_node':'round_one',
        'context':{'request':'original task','intent_contract':{'round_number':1}}}})
    child=store.load(job.flow_id)
    assert parent.status=='suspended' and child.instance_id=='02'
    assert job.suspended_flows[-1]['context']['intent_contract']['round_number']==1
    child.status='failed';child.node_outputs={'execute':{'ok':False,'error':'real failure'}}
    merge_child(worker,parent,child,job.suspended_flows[-1])
    controller.resume(parent,child_flow_id=child.flow_id)
    assert parent.ready_node_ids==['settle_one']
    receipt=json.loads((tmp_path/'state/cycles/j/round_one.json').read_text())
    assert receipt['node_outputs']['execute']['error']=='real failure'
    assert not parent.node_outputs['round_one']['ok']


def test_embedded_benchmark_child_receives_isolated_run_context(tmp_path):
    store = EventFlowStore(tmp_path); controller = EventFlowController(store)
    flows = build_flow_registry(); catalog = build_catalog()
    worker = SimpleNamespace(root=tmp_path, store=store, controller=controller, flows=flows)
    parent = controller.start(flows.get('project_cycle'), catalog_version=catalog.version,
        task_id='j', project_id='molecular_generation', instance_id='01')
    job = JobRecord(job_id='j', project_id='molecular_generation', assigned_instance='01')
    benchmark = {'run_id':'bench_embedded', 'protocol_id':'pk_target_feature_v1',
                 'checkpoint_policy_ref':'protocol'}
    start_child(worker, job, parent, {'cycle_child': {
        'flow':'benchmark_experiment', 'owner_node':'benchmark',
        'record_name':'embedded_benchmark',
        'context':{'benchmark':benchmark, 'intent_contract':{'benchmark':benchmark}}}})
    child = store.load(job.flow_id)
    assert child.flow_type == 'benchmark_experiment'
    assert child.run_context['run_mode'] == 'benchmark'
    assert child.run_context['benchmark_run_id'] == 'bench_embedded'
    assert child.run_context['benchmark_protocol_id'] == 'pk_target_feature_v1'
    assert child.run_context['catalog_version'] == catalog.version


def test_cycle_delivery_has_distinct_receipts_and_rejects_unreviewed_text(tmp_path):
    from partner.events.delivery import send_text
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j',instance_id='02',sender_id='test')
    params={'channel':'qq','intent_contract':{'execution_constraints':{'evolution_cycle':True}},
        'flow_outputs':{'message_critic':{'ok':True,'message':'verified answer'}},'node_id':'send'}
    a=send_text(ctx,{**params,'flow_id':'first'})
    b=send_text(ctx,{**params,'flow_id':'second'})
    assert a['receipt']['path']!=b['receipt']['path']
    failed=send_text(ctx,{**params,'flow_outputs':{'message_critic':{'ok':False,'message':'unsafe'}}})
    assert not failed['ok'] and 'receipt' not in failed


def test_cycle_local_delivery_settlement_persists_receipts_for_finish(tmp_path):
    from partner.events import cycle
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j',instance_id='02')
    d=tmp_path/'state/cycles/j';d.mkdir(parents=True)
    common={'flow_outputs':{'send':{'delivered':True,'delivery_kind':'text'},
                            'final_send':{'delivered':True,'delivery_kind':'text'}}}
    cycle.delivery_settle(ctx,{**common,'node_id':'text_ack'})
    cycle.delivery_settle(ctx,{**common,'node_id':'final_ack'})
    (d/'report.json').write_text(json.dumps({'node_outputs':{
        'send':{'delivered':True,'delivery_kind':'pdf'}}}))
    cycle.delivery_settle(ctx,{'node_id':'report_ack'})
    (d/'partner_audit.json').write_text('{}')
    (d/'evolution_gate.json').write_text('{}')
    result=cycle.finish(ctx,{})['semantic_output']
    assert result['delivery_verified'] is True
    assert result['post_run_audit_completed'] is True
    assert result['evolution_gate_completed'] is True


def test_cycle_delivery_ack_wait_is_nonblocking_and_resumes_from_platform_receipt(tmp_path):
    from partner.events import cycle
    import time
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='jasync',instance_id='02')
    outbound=tmp_path/'state/application/outbound/02/message.json'
    outbound.parent.mkdir(parents=True); outbound.write_text('{}')
    params={'node_id':'text_ack','flow_outputs':{'send':{
        'receipt':{'path':str(outbound)},'delivery_kind':'text'}}}
    started=time.monotonic(); waiting=cycle.delivery_settle(ctx,params)
    assert time.monotonic()-started < 1
    assert waiting['status']=='waiting' and waiting['background_task_id']=='delivery_ack:text_ack'
    outbound.with_suffix('.sent').write_text(json.dumps({
        'delivery_state':'sent','text_delivered':True,
        'component_acks':[{'kind':'text'}]}))
    done=cycle.delivery_settle(ctx,params)
    assert done['ok'] and done['status']=='completed'
    assert done['semantic_output']['delivery_state']=='sent'


def test_cycle_web_delivery_uses_visible_projection_not_qq_queue(tmp_path):
    from partner.events import cycle
    from partner.events.delivery import send_text
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='jweb',instance_id='02',
                        sender_id='local-operator',channel='web')
    sent=send_text(ctx,{'message':'visible in run trace','channel':'web'})
    assert sent['web_visible'] is True and sent['delivered'] is False
    assert sent['receipt']['channel']=='web'
    assert not (tmp_path/'state/application/outbound/02').exists()
    d=tmp_path/'state/cycles/jweb';d.mkdir(parents=True)
    common={'flow_outputs':{'send':sent,'final_send':sent}}
    cycle.delivery_settle(ctx,{**common,'node_id':'text_ack'})
    cycle.delivery_settle(ctx,{**common,'node_id':'final_ack'})
    (d/'partner_audit.json').write_text('{}')
    (d/'evolution_gate.json').write_text('{}')
    result=cycle.finish(ctx,{})['semantic_output']
    assert result['delivery_verified'] is True
    assert result['text_delivery']['delivery_state']=='web_visible'


def test_explicit_second_phase_cannot_be_skipped_by_early_model_completion(tmp_path, monkeypatch):
    from partner.events import cycle
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j',instance_id='02')
    params={'project_id':'p','request':'第一轮建立基线，后一轮增加x2',
            'intent_contract':{'original_request':'第一轮建立基线，后一轮增加x2',
                'execution_constraints':{'max_rounds':2}}}
    cycle.initialize(ctx,params)
    d=tmp_path/'state/cycles/j'
    (d/'round_one.json').write_text(json.dumps({'status':'completed','files':['baseline.json'],
        'node_outputs':{'plan':{'semantic_output':{'selected':{}}},
                        'verify':{'business_delta':True,'semantic_output':{'verified':True}},
                        'reflect':{'semantic_output':{}},'core_settlement':{'semantic_output':{}}}}))
    monkeypatch.setattr(cycle,'call_model',lambda *a,**k:(json.dumps({
        'route':'complete','objective_complete':True,'reason':'baseline passed',
        'unresolved':[]}),{}))
    settled=cycle.round_settle(ctx,{'round_number':1})
    assert settled['primary_route']=='continue_project'
    assert settled['continue_iteration'] is True
    assert settled['semantic_output']['explicit_protocol_floor']==2


def test_explicit_learning_checkpoint_cannot_be_skipped(tmp_path, monkeypatch):
    from partner.events import cycle
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='jlearn',instance_id='02')
    request='第一轮建立基线，随后必须执行主动学习，第二轮消费学习结果'
    params={'project_id':'p','request':request,
            'intent_contract':{'original_request':request,
                'execution_constraints':{'max_rounds':2}}}
    cycle.initialize(ctx,params)
    d=tmp_path/'state/cycles/jlearn'
    (d/'round_one.json').write_text(json.dumps({'status':'completed',
        'node_outputs':{'plan':{'semantic_output':{'selected':{}}},
                        'verify':{'business_delta':True,'semantic_output':{'verified':True}},
                        'reflect':{'semantic_output':{}},'core_settlement':{'semantic_output':{}}}}))
    monkeypatch.setattr(cycle,'call_model',lambda *a,**k:(json.dumps({
        'route':'continue_project','objective_complete':False,'reason':'baseline passed'}),{}))
    settled=cycle.round_settle(ctx,{'round_number':1})
    assert settled['primary_route']=='active_learning'
    assert settled['semantic_output']['explicit_learning_checkpoint'] is True


def test_frozen_new_reproducer_matches_both_arms_and_expectations(tmp_path,monkeypatch):
    repo=tmp_path/'repo';(repo/'partner').mkdir(parents=True);(repo/'benchmark').mkdir()
    (repo/'partner/__init__.py').write_text('')
    (repo/'partner/small.py').write_text('def inc(x):\n    return x - 1\n')
    (repo/'benchmark/test_regression.py').write_text('from partner.small import inc\ndef test_type():\n    assert isinstance(inc(1), int)\n')
    monkeypatch.setattr(experiment,'REPO',repo)
    expectations=[{'test_name':'test_increment','kind':'repair','description':'increment rather than decrement'}]
    contract={'test_code':'from partner.small import inc\ndef test_increment():\n    assert inc(1) == 2\n',
              'reproducer_names':['test_increment'],'regression_tests':['benchmark/test_regression.py']}
    frozen=experiment.freeze(tmp_path/'trial',contract,expectations)
    patch,targets,corrections=experiment.patch_from_edits(frozen,[{'path':'partner/small.py','old':'return x - 1','new':'return x + 1'}])
    m=isolate(tmp_path/'ws',{'unified_diff':patch,**{k:frozen[k] for k in ('reproducer_tests','regression_tests')}},repo=frozen['repo'])
    b=execute(tmp_path/'ws',m['experiment_id'],'baseline');a=execute(tmp_path/'ws',m['experiment_id'],'candidate')
    assert compare(tmp_path/'ws',b,a)['improved']
    assert experiment.expectation_compare(b,a,frozen)[0]['status']=='met'
    assert 'x - 1' in (repo/'partner/small.py').read_text()
    assert experiment.expectation_compare(b,{},frozen)[0]['status']=='unknown'


def test_cycle_has_barrier_after_memory_and_no_old_recursive_evolution():
    registry=build_flow_registry();flow=registry.get('project_cycle')
    assert flow.node('partner_audit').depends_on==('seal',)
    assert flow.node('evolve').depends_on==('evolution_gate',)
    assert flow.node('seal').depends_on==('assess',)
    # Audit/evolution settle before FinalRunState.  Every renderer and memory
    # projection then consumes that one immutable truth object.
    assert flow.node('final_state').depends_on==('evolve',)
    assert flow.node('narrative').depends_on==('final_state',)
    assert flow.node('experience').depends_on==('channel_verify',)
    # Required deterministic benchmark is now settled before open-ended
    # research so a deadline cannot strand it after the work window.
    assert flow.node('benchmark').depends_on==('corpus_eligibility',)
    assert flow.node('iterate').depends_on==('benchmark_settle',)
    assert flow.node('benchmark_settle').depends_on==('benchmark',)
    assert flow.node('assess').depends_on==('iterate',)
    assert flow.node('finish').depends_on==('token_aggregate',)
    assert all('reflect_to_evolve' not in n.event_type for n in registry.get('project_cycle_round').nodes)
    evo=registry.get('autonomous_evolution')
    assert evo.node('attempt_loop').depends_on==('freeze',)
    attempt=registry.get('autonomous_evolution_attempt')
    assert attempt.node('candidate').depends_on==()
    assert attempt.node('budget_guard').depends_on==('next_decide',)


def test_learning_improvement_requires_later_matched_project_evidence(tmp_path):
    from partner.events.cycle import learning_downstream_settle
    cycle_dir = tmp_path/'state/cycles/j'; cycle_dir.mkdir(parents=True)
    (cycle_dir/'learning_one.json').write_text(json.dumps({
        'flow_type':'active_learning', 'node_outputs':{'handoff':{'semantic_output':{
            'ready':True, 'evidence_refs':['source-a']}}}}))
    (cycle_dir/'design_two.json').write_text(json.dumps({'learning_handoff_refs':['source-a']}))
    (cycle_dir/'round_two.json').write_text(json.dumps({'node_outputs':{'verify':{
        'semantic_output':{'learning_matched_evidence':{
            'baseline':{'score':0.4}, 'candidate':{'score':0.6}, 'improved':True}}}}}))
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j')
    result=learning_downstream_settle(ctx,{'learning_round':1,'evaluation_round':2})
    assert result['semantic_output']['status']=='improved'
    assert result['semantic_output']['improved'] is True
    (cycle_dir/'round_two.json').write_text(json.dumps({'node_outputs':{'verify':{
        'semantic_output':{'verified':True}}}}))
    result=learning_downstream_settle(ctx,{'learning_round':1,'evaluation_round':2})
    assert result['semantic_output']['status']=='candidate_consumed'
    assert result['semantic_output']['improved'] is False


def test_self_evolution_gate_rejects_project_metric_and_accepts_mechanism(tmp_path):
    from partner.events.cycle import evolution_gate
    cycle_dir=tmp_path/'state/cycles/j';cycle_dir.mkdir(parents=True)
    base={'reproducible':True,'reproducer':'run fixture','independent_evaluator':'assert output',
          'evidence_refs':['evidence.json'],'partner_target_files':['partner/events/cycle.py']}
    (cycle_dir/'partner_audit.json').write_text(json.dumps({'issues':[
        {**base,'id':'rmse','category':'project_science','scope_valid':False},
        {**base,'id':'runtime','category':'partner_mechanism','scope_valid':True}]}))
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j')
    result=evolution_gate(ctx,{})
    semantic=result['semantic_output']
    assert semantic['approved'] and semantic['selected_issue']['id']=='runtime'
    assert semantic['rejected'][0]['id']=='rmse'


def test_self_evolution_gate_prioritizes_execution_blocker_over_log_size(tmp_path):
    from partner.events.cycle import evolution_gate
    cycle_dir=tmp_path/'state/cycles/j';cycle_dir.mkdir(parents=True)
    base={'category':'partner_mechanism','scope_valid':True,'reproducible':True,
          'reproducer':'run fixture','independent_evaluator':'assert output',
          'evidence_refs':['evidence.json'],'partner_target_files':['partner/events/cycle.py']}
    (cycle_dir/'partner_audit.json').write_text(json.dumps({'issues':[
        {**base,'id':'large_log','severity':'medium','causal_priority':30},
        {**base,'id':'execution_blocker','severity':'critical','causal_priority':120}]}))
    result=evolution_gate(SimpleNamespace(workspace=str(tmp_path),job_id='j'),{})
    assert result['semantic_output']['selected_issue']['id']=='execution_blocker'


def test_cycle_report_offers_executable_scalar_metric_comparison(tmp_path):
    from partner.presentation.figure_plan import executable_choices, validate
    from partner.presentation.figures import render, verify_asset
    source=tmp_path/'metrics.json'
    source.write_text(json.dumps({'baseline_rmse':5.1,'candidate_rmse':1.2,'seed':7}))
    sources=[{'evidence_id':'E01','path':str(source),'exists':True}]
    options=executable_choices(sources)
    plan=next(row['plan'] for row in options if row['plan']['kind']=='scalar_bar')
    assert plan['values']=={'Baseline':'baseline_rmse','Candidate':'candidate_rmse'}
    assert validate([plan],sources)[1]==[]
    asset=render({**plan,'id':'F01','title':'RMSE 对比','caption':'同一切分'},
                 tmp_path/'figures',[str(source)])
    assert verify_asset(asset)


def test_cycle_report_recognizes_candidate_record_with_test_metric(tmp_path):
    from partner.presentation.figure_plan import executable_choices
    source=tmp_path/'model_candidate.json'
    source.write_text(json.dumps({'features':['x1','x2'],
        'baseline_rmse':12.8,'test_rmse':0.5,'seed':7}))
    sources=[{'evidence_id':'E01','path':str(source),'exists':True}]
    plan=next(row['plan'] for row in executable_choices(sources)
              if row['plan']['kind']=='scalar_bar')
    assert plan['values']=={'Baseline':'baseline_rmse','Candidate':'test_rmse'}


def test_active_learning_handoff_requires_sources_readings_and_candidate(tmp_path):
    from partner.events.active_learning import handoff_freeze
    ctx=SimpleNamespace(working_dir=str(tmp_path))
    params={'flow_id':'learning','flow_outputs':{
        'retrieve':{'semantic_output':{'sources':[{'url':'https://example.test/source'}]}},
        'read':{'semantic_output':{'readings':[{'url':'https://example.test/source','claims':['x']}]}},
        'synthesize':{'semantic_output':{'findings':['x']}},
        'adoption':{'semantic_output':{'event_type':'project.agent_action','hypothesis':'x helps'}},
    }}
    out=handoff_freeze(ctx,params)
    assert out['ok'] and out['semantic_output']['ready']
    assert out['semantic_output']['improvement_verified'] is False


def test_candidate_cannot_modify_evaluator_or_use_ambiguous_edits(tmp_path):
    with pytest.raises(ValueError):experiment.safe_source('partner/runtime/matched_execution.py')
    with pytest.raises(ValueError):experiment.safe_source('../other.py')


def test_real_worker_drives_two_rounds_and_evolution_without_report_when_disabled(tmp_path):
    from dataclasses import replace
    from partner.runtime.event_worker import EventWorker
    worker=EventWorker(tmp_path,'shared-0',shared_mode=True)
    seen=[]
    def fixture(ctx,params):
        seen.append((params['flow_id'],params['node_id'],ctx.instance_id))
        if params.get('node_id') == 'design_critic':
            sequence=[node.event_type for node in worker.flows.get('project_cycle_round').nodes
                      if node.node_id not in {'input_resolve','design','design_critic'}]
            return {'ok':True,'status':'completed','summary':'frozen executable blueprint','files':[],
                    'semantic_output':{'event_sequence':sequence}}
        if params.get('node_id') == 'next_decide' and params.get('round_number') == 1:
            return {'ok':True,'status':'completed','summary':'continue fixture','files':[],
                    'continue_iteration':True,
                    'semantic_output':{'route':'continue_project','objective_complete':False,
                                       'next_hypothesis':'second distinct hypothesis',
                                       'next_round_goal':'run second candidate','why_not_repeat':'new action'}}
        if params.get('node_id') == 'next_decide':
            return {'ok':True,'status':'completed','summary':'complete fixture','files':[],
                    'semantic_output':{'route':'complete','objective_complete':True}}
        if params.get('node_id') == 'evolution_gate':
            issue={'id':'fixture','category':'partner_mechanism','scope_valid':True,
                   'reproducible':True,'reproducer':'fixture reproducer',
                   'independent_evaluator':'fixture evaluator',
                   'evidence_refs':['fixture evidence'],'partner_target_files':['partner/fixture.py']}
            cycle_dir=tmp_path/'state/cycles/job_cycle';cycle_dir.mkdir(parents=True,exist_ok=True)
            (cycle_dir/'evolution_gate.json').write_text(json.dumps({'approved':True,'selected_issue':issue}))
            return {'ok':True,'status':'completed','summary':'approved fixture','files':[],
                    'evolution_approved':True,'semantic_output':{'approved':True,'selected_issue':issue}}
        return {'ok':True,'status':'completed','summary':'fixture terminal','files':[],
                'semantic_output':{'consumed_request':params.get('request')}}
    keep={'cycle.iteration_controller','cycle.iteration_budget_guard',
          'cycle.report_request','cycle.evolution_request','cycle.finish'}
    for name,spec in list(worker.catalog._events.items()):
        if name not in keep:
            worker.catalog._events[name]=replace(spec,handler=fixture,execution_method='local')
    state=worker.controller.start(worker.flows.get('project_cycle'),catalog_version=worker.catalog.version,
        task_id='job_cycle',project_id='p',instance_id='03')
    job=JobRecord(job_id='job_cycle',flow_id=state.flow_id,flow_type=state.flow_type,project_id='p',
                  assigned_instance='03',origin_instance='03',channel='local',request='do real work',report_policy='none')
    from partner.index.job_repository import init
    init(tmp_path).upsert_from_record(job.to_dict())
    assert worker._try_acquire_lock(job.job_id)
    asyncio.run(worker._run_with_lease(job))
    assert job.status=='completed',job.error
    assert not job.suspended_flows
    receipts=tmp_path/'state/cycles/job_cycle'
    assert all((receipts/name).exists() for name in (
        'iterations/round_0001.json','iterations/round_0002.json','evolve.json','completion.json'))
    assert not (receipts/'report.json').exists()
    assert {inst for _,_,inst in seen}=={'03'}
    flows=[json.loads(p.read_text()) for p in worker.store.directory.glob('*.json')]
    assert len(flows)==4 and all(f['status']=='completed' for f in flows)
    assert len([f for f in flows if f['flow_type']=='project_cycle_round'])==2
    assert not list(worker.jobs_dir.glob('job_*.json'))==[]


def test_audit_keeps_partial_artifacts_from_failed_owned_round(tmp_path):
    from partner.events.cycle import evidence
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='j')
    record = tmp_path / 'state/cycles/j/round_two.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'flow_id': 'f2', 'status': 'failed', 'files': []}))
    partial = tmp_path / 'state/event_runtime/work/j/f2/aggregate.json'
    partial.parent.mkdir(parents=True)
    partial.write_text('{"observations": 3}')
    other = tmp_path / 'state/event_runtime/work/other/f2/private.json'
    other.parent.mkdir(parents=True)
    other.write_text('{}')
    refs = evidence(ctx)
    assert str(partial) in refs and str(other) not in refs
    assert json.loads(record.read_text())['status'] == 'failed'


def test_configured_cycle_default_is_scoped_and_explicit_override_wins(tmp_path, monkeypatch):
    from partner.application.service import PartnerApplicationService
    from partner.events import interaction
    def intent(ctx, params):
        return {'semantic_output': {'route': 'project_iteration', 'dispatch_target': 'project'}}
    for name in ('intent_observe', 'intent_counter_read', 'intent_synthesize'):
        monkeypatch.setattr(interaction, name, intent)
    service = PartnerApplicationService(tmp_path)
    monkeypatch.setattr(service, '_application_config', lambda: {'bounded_evolution_cycle': {'instances': ['02'], 'apply': True}})
    a = service.submit('推进', channel='local', sender_id='test', persona_hint='02')
    b = service.submit('推进', channel='local', sender_id='test', persona_hint='03')
    c = service.submit('推进', channel='local', sender_id='test', persona_hint='02', execution_constraints={'evolution_cycle': False})
    assert a.accepted and a.route == 'project_cycle'
    assert b.accepted and b.route == 'project_iteration'
    assert c.accepted and c.route == 'project_iteration'


def test_intent_explicit_single_round_and_no_report_override_rollout_defaults(tmp_path, monkeypatch):
    from partner.application.service import PartnerApplicationService
    from partner.events import interaction
    def intent(ctx, params):
        return {'semantic_output': {
            'route': 'project_iteration', 'dispatch_target': 'project',
            'execution_constraints': {'max_rounds': 1}, 'report_policy': 'none'}}
    for name in ('intent_observe', 'intent_counter_read', 'intent_synthesize'):
        monkeypatch.setattr(interaction, name, intent)
    service = PartnerApplicationService(tmp_path)
    monkeypatch.setattr(service, '_application_config', lambda: {
        'bounded_evolution_cycle': {'instances': ['02'], 'apply': True}})

    submitted = service.submit('只运行一轮，不生成 PDF', channel='local',
                               sender_id='test', persona_hint='02')
    from partner.index.job_repository import init
    row = init(tmp_path).get_record(submitted.job_id)
    assert submitted.accepted and submitted.route == 'project_cycle'
    assert row['intent_contract']['execution_constraints']['max_rounds'] == 1
    assert row['report_policy'] == 'none'


def test_transport_report_policy_overrides_intent_suppression(tmp_path, monkeypatch):
    from partner.application.service import PartnerApplicationService
    from partner.events import interaction
    def intent(ctx, params):
        return {'semantic_output': {
            'route': 'project_iteration', 'dispatch_target': 'project',
            'report_policy': 'none'}}
    for name in ('intent_observe', 'intent_counter_read', 'intent_synthesize'):
        monkeypatch.setattr(interaction, name, intent)
    service = PartnerApplicationService(tmp_path)
    submitted = service.submit('生成最终报告', channel='web', sender_id='test',
                               persona_hint='02', report_policy='final')
    from partner.index.job_repository import init
    row = init(tmp_path).get_record(submitted.job_id)
    assert submitted.accepted
    assert row['report_policy'] == 'final'


def test_cycle_report_nodes_are_flow_gated_by_report_policy(tmp_path):
    from partner.event_flows import build_flow_registry
    from partner.events.cycle import initialize, report_request
    flow = build_flow_registry().get('project_cycle')
    assert flow.node('report').when_output == 'initialize.report_required'
    assert flow.node('report_ack').when_output == 'initialize.report_required'
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='j')
    out = initialize(ctx, {'project_id': 'p', 'report_policy': 'none',
                           'intent_contract': {'execution_constraints': {'max_rounds': 1}}})
    assert out['report_required'] is False
    assert out['semantic_output']['max_rounds'] == 1
    assert 'cycle_child' not in report_request(ctx, {'report_policy': 'none'})


def test_cycle_finish_does_not_require_pdf_ack_when_report_is_disabled(tmp_path):
    from partner.events.cycle import finish
    directory = tmp_path / 'state/cycles/j'
    directory.mkdir(parents=True)
    (directory / 'cycle_policy.json').write_text(json.dumps({
        'report_required': False}))
    (directory / 'text_ack.json').write_text(json.dumps({'delivery_state': 'sent'}))
    (directory / 'final_ack.json').write_text(json.dumps({'delivery_state': 'sent'}))
    (directory / 'partner_audit.json').write_text('{}')
    (directory / 'evolution_gate.json').write_text(json.dumps({'approved': False}))
    (directory / 'evolve.json').write_text(json.dumps({'status': 'no_change'}))
    out = finish(SimpleNamespace(workspace=str(tmp_path), job_id='j'), {})
    assert out['semantic_output']['delivery_verified'] is True
    assert out['semantic_output']['report_required'] is False


def test_cycle_final_summary_uses_post_reload_production_receipt(tmp_path):
    from partner.events.cycle import final_summary
    directory = tmp_path/'state/cycles/j'; directory.mkdir(parents=True)
    (directory/'evolution_gate.json').write_text(json.dumps({'approved':True,
        'selected_issue':{'id':'event_run_log_repeats_oversized_context'}}))
    (directory/'evolve.json').write_text(json.dumps({'status':'completed','node_outputs':{
        'decision':{'semantic_output':{'decision':'validated_shadow','production_effective':False,
            'comparisons':{'1':{'expectation_results':[{'status':'met'},{'status':'met'}]}}}},
        'record':{'semantic_output':{'valid_matched_experiment':True,'production_effective':True,
            'runtime_verify':{'all_ok':True,'production_effective':True},
            'rollback':{'status':'not_required','production_effective':True}}}}}))
    evolution = directory/'evolution'; evolution.mkdir()
    (evolution/'governance.json').write_text(json.dumps({'issue':{'issue':{'summary':'large repeated log'}}}))
    out=final_summary(SimpleNamespace(workspace=str(tmp_path),job_id='j'),{})
    sem=out['semantic_output']
    assert sem['production_effective'] is True
    assert sem['evidence_verified'] is True
    assert sem['runtime_verified'] is True
    assert '新进程加载验证' in sem['message']


def test_cycle_finish_fails_when_required_final_delivery_is_missing(tmp_path):
    from partner.events.cycle import finish
    directory = tmp_path/'state/cycles/j'; directory.mkdir(parents=True)
    (directory/'cycle_policy.json').write_text(json.dumps({'report_required':False}))
    (directory/'text_ack.json').write_text(json.dumps({'delivery_state':'sent'}))
    (directory/'partner_audit.json').write_text('{}')
    (directory/'evolution_gate.json').write_text('{}')
    (directory/'evolve.json').write_text(json.dumps({'status':'completed'}))
    out=finish(SimpleNamespace(workspace=str(tmp_path),job_id='j'),{
        'flow_outputs':{'final_ack':{'status':'failed'}}})
    assert out['status']=='failed'
    assert out['semantic_output']['delivery_verified'] is False


def test_assessment_prompt_preserves_second_round_after_large_first_context(tmp_path, monkeypatch):
    from partner.events import cycle
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='j')
    directory = tmp_path/'state/cycles/j';directory.mkdir(parents=True)
    for name, text in [('round_one', 'first actual result'), ('round_two', 'SECOND_ROUND_ACTUAL_RESULT')]:
        row = {'flow_id': name, 'status': 'completed', 'files': [],
               'node_outputs': {'plan': {'ok': True, 'semantic_output': {'huge': 'x'*90000}},
                                'execute': {'ok': True, 'summary': text}}}
        (directory/(name+'.json')).write_text(json.dumps(row))
    captured = []
    def model(ctx, **kwargs):
        captured.append(kwargs['prompt'])
        return '{"summary":"both rounds assessed"}', {}
    monkeypatch.setattr(cycle, 'call_model', model)
    cycle.assess(ctx, {'request':'run two rounds'})
    assert 'SECOND_ROUND_ACTUAL_RESULT' in captured[0]
    assert '尚在后续' in captured[0]
    assert len(captured[0]) < 10000


def test_message_review_recovers_critic_timeout_with_degraded_retry(tmp_path, monkeypatch):
    from partner.events import presentation
    from partner.event_fabric import EventFlowStore
    monkeypatch.setattr(EventFlowStore, 'load', lambda *a: SimpleNamespace(recovery_history=[]))
    calls = []; failed = False
    def model(ctx, **kw):
        nonlocal failed
        calls.append(kw['purpose'])
        if kw['purpose'] == 'message_factcheck':
            return '{"unsupported_claims":[]}', {'total_tokens': 2}
        if not failed:
            failed = True
            raise TimeoutError('simulated transport deadline after completed fact audit')
        return '{"accepted":true,"problems":[],"revised_message":""}', {'total_tokens': 3}
    monkeypatch.setattr(presentation, 'call_model', model)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='j')
    params = {'flow_id':'f','node_id':'critic','previous':{'message':'本次读取完成，结果见附件。'}}
    # v8 预期：critic 模型超时不再把异常抛出杀死整个 job（旧行为），而是降级重试；
    # 第一次 critic 调用超时后走 retry（每轮审查都会重跑 factcheck），第二次调用成功即放行。
    result = presentation.message_critic(ctx, params)
    assert result['ok']
    assert calls == ['message_factcheck', 'message_critic', 'message_factcheck', 'message_critic']
    assert result['token_usage']['total_tokens'] == 7


def test_autonomous_context_preserves_aspects_and_each_round_with_bounded_views():
    from partner.events.autonomous_evolution import cycle_view, source_view, ASPECTS
    data = {'rounds': {'round_one': {'status':'completed','nodes':{'plan':{'summary':'first','semantic_output':{'big':'x'*100000}}}},
                       'round_two': {'status':'completed','nodes':{'execute':{'summary':'second'}}}},
            'memory': {'lesson': {'content':'y'*100000,'status':'active'}},
            'report_content':[{'path':'actual.pdf','excerpt':'actual full short report'}],
            'event_terminals':[]}
    view = cycle_view(data)
    assert view['aspects'] == list(ASPECTS)
    assert view['rounds']['round_two']['nodes']['execute']['summary'] == 'second'
    assert view['report_content'][0]['excerpt'] == 'actual full short report'
    assert len(json.dumps(view)) < 7000
    sources = source_view({'files':{str(i):{'source':'code'*20000} for i in range(6)}})
    assert len(json.dumps(sources)) < 26000 and len(sources['files']) == 6


def test_cycle_view_handles_diagnostic_report_without_path():
    from partner.events.autonomous_evolution import cycle_view
    view = cycle_view({
        'report_content': [{'error': 'missing_pdf', 'message': 'no PDF'}],
        'substantive_artifacts': [],
    })
    assert isinstance(view, dict)
    assert view.get('report_content')
    assert view['report_content'][0].get('error')


def test_design_probe_reads_requested_function_beyond_initial_excerpt(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution as evolution
    repo = tmp_path/'repo'; source=repo/'partner/deep.py';source.parent.mkdir(parents=True)
    source.write_text('# context\n'*600+'def helper():\n    return 7\n\ndef actual_target():\n    return helper()\n')
    monkeypatch.setattr(experiment,'REPO',repo)
    ctx=SimpleNamespace(workspace=str(tmp_path/'workspace'),job_id='j')
    directory=evolution.directory(ctx);directory.mkdir(parents=True)
    (directory/'sources.json').write_text(json.dumps({'files':{'partner/deep.py':{'source':'1: # truncated initial excerpt'}}}))
    (directory/'counter.json').write_text(json.dumps({'selected_issue':{'missing':'read partner/deep.py actual_target implementation'}}))
    probe=evolution.probe_target_sources(ctx)
    functions=probe['files']['partner/deep.py']['functions']
    assert {f['function'] for f in functions} == {'actual_target','helper'}
    assert any('return helper()' in f['source'] for f in functions)


def test_extra_source_read_accepts_owned_absolute_paths_and_refuses_empty_read(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution as evolution
    repo=tmp_path/'repo'; source=repo/'partner/actual.py';source.parent.mkdir(parents=True)
    source.write_text('def actual():\n    return 7\n')
    monkeypatch.setattr(experiment,'REPO',repo)
    ctx=SimpleNamespace(workspace=str(tmp_path/'workspace'),job_id='j')
    directory=evolution.directory(ctx);directory.mkdir(parents=True)
    p=directory/'reconsider.json'
    p.write_text(json.dumps({'selected_issue':{'id':'i'},'files':[{'path':str(source)}]}))
    out=evolution.sources(ctx,{'node_id':'sources_extra'})
    assert 'partner/actual.py' in out['semantic_output']['files']
    p.write_text(json.dumps({'selected_issue':{'id':'i'},'files':[{'path':'/etc/passwd'}]}))
    with pytest.raises(ValueError, match='none of the requested'):
        evolution.sources(ctx,{'node_id':'sources_extra'})


def test_old_evolution_keeps_recovery_graph_and_new_one_has_bounded_reconsideration():
    registry=build_flow_registry()
    old=registry.get('autonomous_evolution',version='1.0.0')
    new=registry.get('autonomous_evolution')
    assert old.node('tests').depends_on == ('design',)
    assert new.node('reconsider').depends_on == ('design',)
    assert new.node('target_consistency').depends_on == ('design_confirm',)
    assert new.node('tests').depends_on == ('target_consistency',)


def test_freeze_rejects_fake_import_tree_and_unexecuted_expectations(tmp_path, monkeypatch):
    repo=tmp_path/'repo'; (repo/'partner').mkdir(parents=True);(repo/'benchmark').mkdir()
    (repo/'benchmark/test_existing.py').write_text('def test_existing(): pass\n')
    monkeypatch.setattr(experiment,'REPO',repo)
    base={'reproducer_names':['test_repair'],'regression_tests':['benchmark/test_existing.py']}
    expectations=[{'test_name':'test_repair','kind':'repair'}]
    with pytest.raises(ValueError,match='real Partner tree'):
        experiment.freeze(tmp_path/'fake',{**base,'test_code':"import sys\nsys.modules['partner'] = None\ndef test_repair(): pass\n"},expectations)
    with pytest.raises(ValueError,match='actually run'):
        experiment.freeze(tmp_path/'missing',{**base,'test_code':'def test_repair(): pass\ndef test_other(): pass\n'},
                          expectations+[{'test_name':'test_other','kind':'non_regression'}])


def test_no_change_must_execute_frozen_behavior_and_never_claim_candidate_improvement(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution as evolution
    repo=tmp_path/'repo'; (repo/'partner').mkdir(parents=True);(repo/'benchmark').mkdir()
    (repo/'partner/__init__.py').write_text('')
    (repo/'partner/behavior.py').write_text('def value(): return 7\n')
    (repo/'benchmark/test_existing.py').write_text('def test_existing(): pass\n')
    monkeypatch.setattr(experiment,'REPO',repo)
    ctx=SimpleNamespace(workspace=str(tmp_path/'workspace'),job_id='j')
    d=evolution.directory(ctx);d.mkdir(parents=True)
    plan={'test_code':'from partner.behavior import value\ndef test_current_behavior(): assert value() == 7\n',
          'reproducer_names':['test_current_behavior'],'regression_tests':['benchmark/test_existing.py'],
          'expectations':[{'test_name':'test_current_behavior','kind':'non_regression'}]}
    frozen=experiment.freeze(d,plan,plan['expectations']);frozen['ready']=True
    for n,v in [('design',{'no_change':True,'target_files':[]}),('tests',plan),('freeze',frozen)]:
        (d/(n+'.json')).write_text(json.dumps(v))
    baseline=evolution.execution('baseline')(ctx,{'node_id':'baseline_1','attempt':1})['semantic_output']
    assert baseline['executed'] and baseline['exit_code']==0
    comparison=evolution.compare(ctx,{'node_id':'compare_1','attempt':1})['semantic_output']
    assert comparison['no_change_verified'] and not comparison['improved'] and not comparison['qualified']
    skipped=evolution.candidate(ctx,{'node_id':'candidate_1','attempt':1})['semantic_output']
    assert skipped['skipped']
    assert evolution.decision(ctx,{'node_id':'decision'})['semantic_output']['decision']=='no_change_verified'


def test_memory_schema_preserves_model_content_and_resume_avoids_new_call(tmp_path, monkeypatch):
    from partner.events import cycle
    from partner.memory import EventMemory
    calls=[]; rows=[]
    monkeypatch.setattr(cycle,'call_model',lambda *a,**k:(calls.append(k) or ('{"observation":"only a candidate ability"}',{})))
    monkeypatch.setattr(EventMemory,'append_semantic',lambda self,kind,value:rows.append(value) or 'memory/path')
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j');cycle.folder(ctx).mkdir(parents=True,exist_ok=True)
    params={'kind':'growth','project_id':'p'}
    first=cycle.memory_update(ctx,params)['semantic_output'];second=cycle.memory_update(ctx,params)['semantic_output']
    assert first==second and len(calls)==1 and len(rows)==1
    assert first['content']['observation']=='only a candidate ability'
    assert first['status']=='candidate' and first['production_effective'] is False


def test_post_delivery_evolution_does_not_emit_project_wait_notice(tmp_path):
    from partner.runtime.wait_notifications import enqueue_if_due
    d=tmp_path/'state/cycles/j';d.mkdir(parents=True)
    (d/'report_ack.json').write_text(json.dumps({'delivery_state':'sent','pdf_delivered':True}))
    job=SimpleNamespace(channel='qq',flow_type='autonomous_evolution',job_id='j')
    assert enqueue_if_due(SimpleNamespace(root=tmp_path),job,SimpleNamespace(),now=10**12) is None
    assert not (tmp_path/'state/application/wait_notices').exists()


def test_reflect_to_evolve_honors_explicit_disabled_contract(tmp_path):
    from types import SimpleNamespace
    from partner.events.evolution_pipeline import reflect_to_evolve

    out = reflect_to_evolve(SimpleNamespace(workspace=str(tmp_path)), {
        'intent_contract': {'execution_constraints': {'evolution_cycle': False}}
    })
    sem = out['semantic_output']
    assert sem['decision'] == 'disabled_by_contract'
    assert sem['dispatched_to_self_evolution'] is False
    assert not (tmp_path / 'state/event_flows').exists()
