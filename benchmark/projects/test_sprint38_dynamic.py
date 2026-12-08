import json
from pathlib import Path
from types import SimpleNamespace

from partner.event_fabric.flows import EventFlowController, EventFlowStore
from partner.event_flows.registry import build_flow_registry
from partner.events.cycle import (initialize, iteration_controller, iteration_budget_guard,
                                  iteration_next_decide, round_request,
                                  benchmark_request, benchmark_settle)
from partner.events.autonomous_evolution import attempt_controller
from partner.events.active_learning import source_retrieve
from partner.events.project import _learning_matched_evidence, _deterministic_paired_audit
from partner.events.project import outcome_reflect
from partner.application.service import _duration_constraints_from_text


def ctx(tmp_path, job='job'):
    return SimpleNamespace(workspace=str(tmp_path), job_id=job, project_id='p', instance_id='01')


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def test_ordinary_message_can_declare_three_hour_continuation():
    value=_duration_constraints_from_text('请持续运行三小时，按证据自主迭代')
    assert value['continuation_mode']=='until_deadline'
    assert value['run_duration_seconds']==10800
    assert _duration_constraints_from_text('这个实验用了三小时') == {}


def test_job_id_parser_stops_before_chinese_prose():
    from partner.runtime.action_execution import _job_id_from_prompt
    assert _job_id_from_prompt('Job ID=job_be5260ad99a64c23。需要记录真实结果') == 'job_be5260ad99a64c23'


def test_explicit_active_learning_objective_requires_one_learning_flow(tmp_path):
    c = ctx(tmp_path)
    out = initialize(c, {
        'request': '本任务的目标是主动学习本地资料，提出新假设并证明后续消费',
        'intent_contract': {'execution_constraints': {'max_rounds': 4}},
    })
    assert out['semantic_output']['explicit_learning_checkpoint'] is True
    assert out['semantic_output']['learning_policy'] == 'require_once'


def test_deadline_mode_stops_repeated_runtime_failure_instead_of_spinning(tmp_path):
    c = ctx(tmp_path); base = tmp_path/'state/cycles/job'
    write_json(base/'cycle_policy.json', {
        'continuation_mode':'until_deadline', 'run_until_epoch':9999999999,
        'finalization_reserve_seconds':600, 'minimum_rounds':1,
        'explicit_learning_checkpoint':False})
    failed = {'execute': {'status':'failed','error':'provider produced no executable command'},
              'verify': {'semantic_output': {'verified':False,
                         'execution':{'execution_status':'failed','error':'provider produced no executable command'}}},
              'next_decide': {'semantic_output': {'route':'continue_project',
                         'information_gain':'runtime failure only',
                         'next_hypothesis':'retry frozen action','next_round_goal':'retry'}}}
    first = iteration_budget_guard(c, {'round_number':1,'flow_outputs':failed})['semantic_output']
    assert first['route'] == 'continue_project' and first['failure_signature']
    second = iteration_budget_guard(c, {'round_number':2,'flow_outputs':failed})['semantic_output']
    assert second['route'] == 'self_repair'
    assert second['terminal_mechanism_blocker'] is True
    assert 'repeated_partner_mechanism_failure' in second['guard_reasons']


def child(route, **extra):
    return {'status':'completed','node_outputs':{'budget_guard':{
        'semantic_output':{'route':route, **extra}}}}


def test_repeat_owner_reopens_only_controller_node(tmp_path):
    flows=build_flow_registry(); store=EventFlowStore(tmp_path); ctl=EventFlowController(store)
    state=ctl.start(flows.get('project_cycle'),catalog_version='c',task_id='j',project_id='p',instance_id='01')
    state.ready_node_ids=['iterate']; state.completed_node_ids=['initialize','iterate']
    ctl.suspend_for_child(state,resume_node_id='iterate',child_flow_id='child',reason='loop',repeat_owner=True)
    resumed=ctl.resume(state,child_flow_id='child')
    assert resumed.ready_node_ids == ['iterate']
    assert resumed.completed_node_ids == ['initialize']


def test_project_controller_can_run_four_evidence_driven_rounds(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    initialize(c, {'intent_contract':{'execution_constraints':{'max_rounds':4}},'report_policy':'none'})
    params={'node_id':'iterate','request':'research','intent_contract':{}}
    out=iteration_controller(c,params)
    for number in range(1,5):
        request=out['cycle_child']
        assert request['record_name'] == f'iterations/round_{number:04d}'
        assert request['repeat_owner'] is True
        route='continue_project' if number < 4 else 'complete'
        write_json(base/f'iterations/round_{number:04d}.json',child(route,objective_complete=number==4))
        out=iteration_controller(c,params)
        if number < 4:
            assert out['cycle_child']['record_name'] == f'iterations/round_{number+1:04d}'
            continue
        assert 'cycle_child' not in out
        assert out['semantic_output']['terminal_route'] == 'complete'
    state=json.loads((base/'iteration_state.json').read_text())
    assert [r['round_number'] for r in state['history']] == [1,2,3,4]


def test_project_controller_stops_after_one_round(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    initialize(c, {'intent_contract':{'execution_constraints':{'max_rounds':5}},'report_policy':'none'})
    params={'node_id':'iterate','request':'research','intent_contract':{}}
    assert iteration_controller(c,params)['cycle_child']
    write_json(base/'iterations/round_0001.json',child('complete',objective_complete=True))
    out=iteration_controller(c,params)
    assert 'cycle_child' not in out and out['semantic_output']['terminal_route']=='complete'


def test_deadline_cycle_reopens_completed_hypothesis_and_has_no_round_cap(tmp_path, monkeypatch):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    monkeypatch.setattr('partner.events.cycle.time.time', lambda: 1000)
    initialized=initialize(c, {'intent_contract':{'execution_constraints':{
        'continuation_mode':'until_deadline','run_duration_seconds':10800,
        'finalization_reserve_seconds':600}},'report_policy':'none'})
    policy=initialized['semantic_output']
    assert policy['max_rounds'] is None and policy['run_until_epoch']==11800
    params={'round_number':1,'flow_outputs':{'next_decide':{'semantic_output':{
        'route':'complete','objective_complete':True,'information_gain':'measured delta',
        'next_hypothesis':'done','next_round_goal':'done'}}}}
    guarded=iteration_budget_guard(c,params)['semantic_output']
    assert guarded['route']=='continue_project'
    assert 'deadline_mode_reopens_next_research_question' in guarded['guard_reasons']
    write_json(base/'iteration_state.json',{'phase':'ready','next_round':51,'history':[]})
    child_out=iteration_controller(c,{'node_id':'iterate','request':'research','intent_contract':{}})
    assert child_out['cycle_child']['record_name']=='iterations/round_0051'


def test_deadline_cycle_enters_finalization_reserve(tmp_path, monkeypatch):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    write_json(base/'cycle_policy.json',{
        'continuation_mode':'until_deadline','run_until_epoch':1100,
        'finalization_reserve_seconds':600,'minimum_rounds':1,'max_rounds':None})
    monkeypatch.setattr('partner.events.cycle.time.time', lambda: 1000)
    out=iteration_controller(c,{'node_id':'iterate','request':'research','intent_contract':{}})
    assert 'cycle_child' not in out
    assert out['semantic_output']['terminal_route']=='deadline_reached'


def test_conditional_learning_does_not_become_mandatory_checkpoint(tmp_path, monkeypatch):
    c=ctx(tmp_path)
    monkeypatch.setattr('partner.events.cycle.time.time', lambda: 1000)
    out=initialize(c, {'request':'只有明确知识缺口时才触发主动学习；学习 handoff 必须被后续消费',
        'intent_contract':{'execution_constraints':{
            'continuation_mode':'until_deadline','run_duration_seconds':10800}}})
    assert out['semantic_output']['explicit_learning_checkpoint'] is False


def test_project_controller_inserts_learning_then_next_round(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    initialize(c, {'intent_contract':{'execution_constraints':{'max_rounds':3}},'report_policy':'none'})
    params={'node_id':'iterate','request':'research','intent_contract':{}}
    iteration_controller(c,params)
    write_json(base/'iterations/round_0001.json',child('active_learning',epistemic_gap='missing method evidence'))
    learn=iteration_controller(c,params)['cycle_child']
    assert learn['flow']=='active_learning' and learn['record_name']=='iterations/learning_after_0001'
    write_json(base/'iterations/learning_after_0001.json',{'status':'completed','node_outputs':{
        'handoff': {'semantic_output': {'ready': True}}}})
    nxt=iteration_controller(c,params)['cycle_child']
    assert nxt['record_name']=='iterations/round_0002'


def test_project_controller_stops_when_learning_handoff_failed(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    initialize(c, {'intent_contract':{'execution_constraints':{'max_rounds':3}},'report_policy':'none'})
    params={'node_id':'iterate','request':'research','intent_contract':{}}
    iteration_controller(c,params)
    write_json(base/'iterations/round_0001.json',child('active_learning',epistemic_gap='missing evidence'))
    iteration_controller(c,params)
    write_json(base/'iterations/learning_after_0001.json',{'status':'failed','node_outputs':{}})
    out=iteration_controller(c,params)
    assert 'cycle_child' not in out
    assert out['semantic_output']['terminal_route']=='learning_failed'


def test_deadline_controller_recovers_from_failed_learning_as_negative_evidence(tmp_path, monkeypatch):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    monkeypatch.setattr('partner.events.cycle.time.time', lambda: 1000)
    initialize(c, {'intent_contract':{'execution_constraints':{
        'continuation_mode':'until_deadline','run_duration_seconds':10800,
        'finalization_reserve_seconds':600}},'report_policy':'none'})
    params={'node_id':'iterate','request':'research','intent_contract':{}}
    first=iteration_controller(c,params)
    assert first['cycle_child']['record_name']=='iterations/round_0001'
    write_json(base/'iterations/round_0001.json',child('active_learning',epistemic_gap='missing'))
    learn=iteration_controller(c,params)
    assert learn['cycle_child']['record_name']=='iterations/learning_after_0001'
    # First learning failure in deadline mode grants one source-recovery retry
    # (different query/sources), never an immediate project stop.
    write_json(base/'iterations/learning_after_0001.json',{'status':'failed','node_outputs':{}})
    retry=iteration_controller(c,params)
    assert retry['cycle_child']['flow']=='active_learning'
    assert retry['cycle_child']['record_name']=='iterations/learning_after_0001'
    assert retry['cycle_child']['context']['intent_contract'].get('learning_recovery_attempt')==2
    # Second failure is negative evidence: recover the project into round_0002.
    write_json(base/'iterations/learning_after_0001.json',{'status':'failed','node_outputs':{}})
    out=iteration_controller(c,params)
    assert out['cycle_child']['record_name']=='iterations/round_0002'
    state=json.loads((base/'iteration_state.json').read_text())
    assert state['learning_failure_recovered'] is True


def test_source_retrieve_consumes_download_plan_urls(tmp_path, monkeypatch):
    c=ctx(tmp_path); c.adapter=SimpleNamespace(); c.working_dir=str(tmp_path/'work')
    def fake_fetch(url, directory):
        path=Path(directory)/'source.txt'; path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('source evidence',encoding='utf-8')
        return {'url':url,'text_path':str(path),'sha256':'abc'}
    monkeypatch.setattr('partner.runtime.source_evidence.fetch',fake_fetch)
    out=source_retrieve(c,{'flow_id':'flow','flow_outputs':{'source_plan':{
        'semantic_output':{'download_plan':[{'url':'https://example.org/paper.pdf'}]}}}})
    assert out['status']=='completed'
    assert out['semantic_output']['sources'][0]['url']=='https://example.org/paper.pdf'


def test_source_retrieve_prefers_declared_local_learning_root(tmp_path, monkeypatch):
    local=tmp_path/'local'; local.mkdir()
    (local/'manifest.json').write_text(json.dumps({'method':'frozen group split','detail':'x'*120}))
    (local/'README.md').write_text('# Method\n'+'source bound details '*20)
    (local/'run_arm.py').write_text('"""frozen runner"""\n'+'# implementation\n'*20)
    c=ctx(tmp_path); c.adapter=SimpleNamespace(); c.working_dir=str(tmp_path/'work')
    monkeypatch.setattr('partner.runtime.source_evidence.fetch',
                        lambda *a,**k: (_ for _ in ()).throw(AssertionError('network must not run')))
    out=source_retrieve(c,{'flow_id':'flow','intent_contract':{'execution_constraints':{
        'local_learning_root':str(local)}},'flow_outputs':{'source_plan':{
        'semantic_output':{'download_plan':[{'url':'https://example.org/remote'}]}}}})
    sources=out['semantic_output']['sources']
    assert out['status']=='completed' and len(sources)==3
    assert all(row['source_kind']=='declared_local_evidence' for row in sources)
    assert all(Path(row['text_path']).is_file() for row in sources)



def test_source_retrieve_evidence_refs_do_not_disable_external_fetch(tmp_path, monkeypatch):
    # Regression: context evidence files (handoff.json, input_consumption.json)
    # passed via evidence_refs must NOT elevate into a declared local root ('/').
    # Otherwise declared_local_mode skips every external URL planned by
    # source_plan and the active-learning run consumes only local cache.
    work=tmp_path/'work'; work.mkdir()
    (work/'handoff.json').write_text(json.dumps({'ready':False}),encoding='utf-8')
    (work/'input_consumption.json').write_text(json.dumps({'consumed':[]}),encoding='utf-8')
    c=ctx(tmp_path); c.adapter=SimpleNamespace(); c.working_dir=str(work)
    seen={}
    def fake_fetch(url, directory, **kw):
        seen['url']=url
        directory=Path(directory); directory.mkdir(parents=True,exist_ok=True)
        (directory/'source.txt').write_text('external body '*40,encoding='utf-8')
        return {'url':url,'text_path':str(directory/'source.txt'),'sha256':'x'}
    monkeypatch.setattr('partner.runtime.source_evidence.fetch',fake_fetch)
    out=source_retrieve(c,{'flow_id':'flow','evidence_refs':[str(work/'handoff.json'),str(work/'input_consumption.json')],
        'flow_outputs':{'source_plan':{'semantic_output':{
        'download_plan':[{'url':'https://arxiv.org/abs/2309.14857'}]}}}})
    assert out['status']=='completed'
    sources=out['semantic_output']['sources']
    assert 'arxiv.org' in seen.get('url','') and not seen['url'].startswith('file-evidence'), f"external fetch did not run: {seen}"
    assert sources and any(r.get('source_kind') in ('paper','code','doc') for r in sources)
    assert all(r.get('source_kind')!='declared_local_evidence' for r in sources)

def test_learning_comparison_accepts_common_rmse_field_names(tmp_path):
    handoff=tmp_path/'handoff.json'; write_json(handoff,{'ready':True})
    comparison=tmp_path/'significance_report.json'
    write_json(comparison,{'baseline_rmse':.78,'candidate_rmse':.65})
    result=_learning_matched_evidence(
        SimpleNamespace(job_id='job_current',workspace=str(tmp_path)),
        {'intent_contract':{'learning_handoff_path':str(handoff)}},
        [{'path':str(comparison),'valid':True}])
    assert result['baseline']==.78 and result['candidate']==.65
    assert result['improved'] is True


def test_budget_guard_rejects_duplicate_next_hypothesis(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    write_json(base/'cycle_policy.json',{'max_rounds':5,'minimum_rounds':1})
    params={'round_number':1,'flow_outputs':{'next_decide':{'semantic_output':{
        'route':'continue_project','next_hypothesis':'same','next_round_goal':'same goal',
        'information_gain':'new','why_not_repeat':'first'}}}}
    first=iteration_budget_guard(c,params)['semantic_output']; assert first['route']=='continue_project'
    params['round_number']=2
    second=iteration_budget_guard(c,params)['semantic_output']
    assert second['route']=='stop' and 'duplicate_next_action' in second['guard_reasons']


def test_evolution_attempt_count_is_dynamic(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job/evolution'
    params={'node_id':'attempt_loop','intent_contract':{'execution_constraints':{'max_evolution_attempts':4}}}
    first=attempt_controller(c,params)['cycle_child']; assert first['record_name'].endswith('attempt_0001')
    write_json(base/'attempts/attempt_0001.json',child('revise'))
    second=attempt_controller(c,params)['cycle_child']; assert second['record_name'].endswith('attempt_0002')
    write_json(base/'attempts/attempt_0002.json',child('revise'))
    third=attempt_controller(c,params)['cycle_child']; assert third['record_name'].endswith('attempt_0003')
    write_json(base/'attempts/attempt_0003.json',child('accept'))
    done=attempt_controller(c,params)
    assert 'cycle_child' not in done and len(done['semantic_output']['history'])==3


def test_round_three_request_references_immediately_previous_round(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    initialize(c, {'intent_contract':{'execution_constraints':{'max_rounds':4}},
                   'report_policy':'none'})
    write_json(base/'design_three.json', {'round_goal':'paired bootstrap audit'})
    write_json(base/'iterations/round_0002.json', {
        'node_outputs':{'reflect':{'semantic_output':{'lesson':'candidate measured'}}},
        'files':['candidate.json']})
    out=round_request(c, {'round_number':3,'node_id':'iterate','request':'study',
                          'intent_contract':{'original_request':'four-stage study'}})
    request=out['cycle_child']['context']['request']
    assert 'round_0002.json' in request and '第 2 轮真实产物' in request
    assert '第一轮真实产物' not in request


def test_embedded_benchmark_is_a_typed_project_cycle_child(tmp_path):
    c = ctx(tmp_path)
    contract = {
        'benchmark': {'run_id': 'bench_fixed', 'protocol_id': 'p1',
                      'inputs': {'dataset_path': '/tmp/data.csv'},
                      'checkpoint_policy_ref': 'protocol'},
        'execution_constraints': {'benchmark_embedded': True},
    }
    out = benchmark_request(c, {'node_id': 'benchmark', 'request': '/benchmark p1',
                                'intent_contract': contract})
    assert out['cycle_child']['flow'] == 'benchmark_experiment'
    assert out['cycle_child']['record_name'] == 'embedded_benchmark'
    assert out['cycle_child']['context']['intent_contract']['mode'] == 'benchmark'


def test_embedded_benchmark_settlement_requires_real_child_record(tmp_path):
    c = ctx(tmp_path)
    contract = {'execution_constraints': {'benchmark_embedded': True}}
    missing = benchmark_settle(c, {'intent_contract': contract})
    assert missing['status'] == 'failed'
    base = tmp_path / 'state/cycles/job'
    write_json(base / 'embedded_benchmark.json', {
        'status': 'completed',
        'node_outputs': {'benchmark_settlement': {
            'semantic_output': {'decision': 'confirmed'}},
            'close': {'semantic_output': {'valid': True}}}})
    settled = benchmark_settle(c, {'intent_contract': contract})
    assert settled['ok'] and settled['semantic_output']['decision'] == 'confirmed'


def test_runtime_failure_cannot_hallucinate_learning_gap(tmp_path, monkeypatch):
    c=ctx(tmp_path)
    monkeypatch.setattr('partner.events.cycle.call_model', lambda *a,**k: (
        json.dumps({'route':'active_learning','epistemic_gap':'need more data',
                    'external_evidence_can_resolve':True}), {}))
    out=iteration_next_decide(c, {'round_number':3,'flow_outputs':{
        'design':{'semantic_output':{'hypothesis':'frozen paired audit',
                                     'round_goal':'execute paired audit'}},
        'verify':{'semantic_output':{'verified':False,'evidence':[],
                    'execution':{'execution_status':'failed','error':'provider returned no command'}}},
        'reflect':{'semantic_output':{'data_scarcity':True}},
        'core_settlement':{'semantic_output':{}}}})
    value=out['semantic_output']
    assert value['route']=='continue_project' and value['runtime_retry'] is True
    assert value['epistemic_gap'] is False
    assert value['next_hypothesis']=='frozen paired audit'


def test_explicit_next_stage_vetoes_unrequested_second_learning_flow(tmp_path):
    c=ctx(tmp_path); base=tmp_path/'state/cycles/job'
    write_json(base/'cycle_policy.json',{'max_rounds':4,'minimum_rounds':4})
    original=('第 2 轮只运行 candidate。\n'
              '第 3 轮不得重新训练、不得搜索新数据；只独立复核已有预测。\n'
              '第 4 轮只做异质性审计。')
    params={'round_number':2,'intent_contract':{'original_request':original},
            'flow_outputs':{'next_decide':{'semantic_output':{
                'route':'active_learning','epistemic_gap':'invented external gap',
                'external_evidence_can_resolve':True,
                'next_hypothesis':'download another dataset'}}}}
    value=iteration_budget_guard(c,params)['semantic_output']
    assert value['route']=='continue_project'
    assert value['epistemic_gap'] is False
    assert 'explicit_next_stage_forbids_learning' in value['guard_reasons']
    assert '不得搜索新数据' in value['next_round_goal']


def test_reflection_rejects_foreign_job_evidence(tmp_path, monkeypatch):
    c=ctx(tmp_path)
    monkeypatch.setattr('partner.events.project._deliberate', lambda *a,**k:{
        'ok':True,'status':'completed','semantic_output':{
            'supported':['old metric says 27 rows'],'data_scarcity':True,
            'epistemic_gap':'need an external dataset',
            'evidence_refs':['/tmp/another_job/report.json']}})
    current=str(tmp_path/'current_metrics.json'); write_json(Path(current),{'n_samples':30056})
    prior={'semantic_output':{'verified':True,'evidence':[{'path':current,'valid':True}]}}
    out=outcome_reflect(c,{'previous':prior})['semantic_output']
    assert out['truth_guard_applied'] is True
    assert out['data_scarcity'] is False and out['epistemic_gap'] is False
    assert out['evidence_refs']==[current]
    assert out['foreign_evidence_refs']==['/tmp/another_job/report.json']


def test_deterministic_paired_audit_runs_without_action_model(tmp_path):
    def arm(path, declared, offset):
        write_json(path, {
            'metrics':{'rmse':.8-offset,'mae':.5-offset,'r2':.2+offset},
            'predictions':[{'sample_id':'s1','y_true':1.0,'y_pred':1.1-offset}],
            'fold_metrics':[{'fold':i,'rmse':.8-offset} for i in range(5)],
            'guardrails':{'no_target_leakage':True,
                'official_test_not_used_for_tuning':True,'within_budget':True},
            'run_config':{'folds':'same','seeds':'same',
                          'features':{'declared_feature':declared}},
            'provenance':{'data_hash':'same'},
        })
    baseline=tmp_path/'baseline.json'; candidate=tmp_path/'candidate.json'
    arm(baseline,None,0); arm(candidate,'target_aac20',.1)
    result=_deterministic_paired_audit([str(baseline),str(candidate)],tmp_path/'work')
    value=json.loads(result.read_text())
    assert value['verdict']=='accept' and value['paired_sample_count']==1
    assert len(value['fold_results'])==5 and all(value['guardrails'].values())
