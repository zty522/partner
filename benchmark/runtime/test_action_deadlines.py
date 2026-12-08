import asyncio
import json
from pathlib import Path
import time
from types import SimpleNamespace
import pytest
from partner.runtime.action_execution import run_command, execute, write_json
from partner.runtime.artifact_checks import check_file
from partner.adapters import direct_api
from partner.adapters.adapter import DirectAdapter


def test_timeout_kills_descendants(tmp_path):
    target = tmp_path/'late.txt'
    result = run_command(f'(sleep 1; echo bad > {target}) & wait', str(tmp_path), .05)
    assert result['timed_out']
    time.sleep(1.1)
    assert not target.exists()


def test_zero_budget_does_not_start_command(tmp_path):
    result = run_command('touch forbidden', str(tmp_path), 0)
    assert not result['executed']
    assert not (tmp_path/'forbidden').exists()


def test_pipeline_preserves_upstream_failure(tmp_path):
    result = run_command("python3 -c 'raise RuntimeError(\"probe failed\")' | head -5", str(tmp_path), 5)
    assert result['executed'] and not result['timed_out']
    assert result['exit_code'] != 0
    assert 'probe failed' in result['output']


def test_explicit_command_deadline_uses_available_action_budget(tmp_path, monkeypatch):
    from partner.runtime.action_execution import command_budget
    replies=iter(['<bash>timeout 2 bash -c "sleep .15; echo measured > result.txt"</bash>','done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**kw:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    assert execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}',seconds=5,command_seconds=.05)=='done'
    assert (tmp_path/'result.txt').read_text().strip()=='measured'
    assert command_budget('cd work && timeout 500 python compute.py',180,20)==20


def test_checkpoint_prevents_replay(tmp_path, monkeypatch):
    replies = iter(['<bash>echo hello > data.txt</bash>', 'done'])
    monkeypatch.setattr(direct_api,'chat', lambda *a,**k: next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda: {'finish_reason':'stop'})
    adapter = DirectAdapter(str(tmp_path))
    assert execute(adapter, f'工作目录={tmp_path}') == 'done'
    (tmp_path/'data.txt').unlink()
    assert execute(adapter, f'工作目录={tmp_path}') == 'done'
    assert not (tmp_path/'data.txt').exists()
    receipt=json.loads((tmp_path/'.execution/command_000.json').read_text())
    assert receipt['exit_code']==0


def test_unknown_side_effect_not_replayed(tmp_path):
    write_json(tmp_path/'.execution/checkpoint.json', {'inflight':{'command':'danger'}})
    with pytest.raises(RuntimeError,match='unknown effects'):
        execute(DirectAdapter(str(tmp_path)), f'工作目录={tmp_path}')


def test_file_size_does_not_prove_valid_data(tmp_path):
    bad=tmp_path/'bad.json';bad.write_text('x'*500)
    assert not check_file(bad)['valid']
    good=tmp_path/'small.json';good.write_text('{"atoms":1}')
    assert check_file(good)['valid']


def test_pdbqt_pose_validation_keeps_scores_and_rejects_partial_pose(tmp_path):
    p=tmp_path/'pose.pdbqt'
    atom=f'ATOM  {1:5d}  C   UNL A{1:4d}    {1.0:8.3f}{2.0:8.3f}{3.0:8.3f}  1.00  0.00     0.100 C'
    p.write_text('MODEL 1\nREMARK VINA RESULT: -6.1 0.0 0.0\n'+atom+'\nENDMDL\n')
    result=check_file(p)
    assert result['valid'] and result['vina_scores']==[-6.1] and result['poses']==1
    p.write_text(p.read_text().replace('ENDMDL\n',''))
    assert not check_file(p)['valid']


def test_background_submission_is_idempotent(tmp_path, monkeypatch):
    from partner.runtime.background_actions import BackgroundActions
    from partner.runtime import background_actions
    from partner.governance import scheduler
    monkeypatch.setattr(scheduler,'effective_max_active',lambda _: 1)
    starts=[]
    monkeypatch.setattr(background_actions.subprocess,'Popen',lambda *a,**k: starts.append(a) or SimpleNamespace(pid=123))
    monkeypatch.setattr(background_actions,'identity',lambda _: 'fixed')
    m=BackgroundActions(tmp_path)
    a=m.submit('key',{'job_id':'j'}, {'action_work':str(tmp_path/'work')})
    b=m.submit('key',{'job_id':'j'}, {'action_work':str(tmp_path/'work')})
    assert a['task_id']==b['task_id'] and len(starts)==1
    assert m.submit('another',{'job_id':'j2'}, {'action_work':str(tmp_path/'w2')})['status']=='capacity_wait'


def test_waiting_event_keeps_identity_and_single_terminal(tmp_path):
    from partner.event_fabric import EventCatalog, EventDefinition, EventLedger, EventFlowStore, EventFlowController
    from partner.event_fabric.flows import EventFlowDefinition, FlowNode
    from partner.event_fabric.runner import EventFlowRunner
    outputs=iter([{'status':'waiting','background_task_id':'action_fixture'}, {'ok':True,'status':'completed','summary':'real result'}])
    catalog=EventCatalog()
    catalog.register(EventDefinition('project.test_wait','project','test',lambda c,p: next(outputs)))
    store=EventFlowStore(tmp_path);controller=EventFlowController(store);ledger=EventLedger(tmp_path)
    definition=EventFlowDefinition('test','1',(FlowNode('execute','project.test_wait'),))
    state=controller.start(definition,catalog_version=catalog.version,task_id='job',project_id='p',instance_id='02')
    runner=EventFlowRunner(catalog=catalog,ledger=ledger,controller=controller)
    first=asyncio.run(runner.run_ready_node(state,definition,'execute',SimpleNamespace()))
    assert not first.flow_state.completed_node_ids
    assert not ledger.recent_summaries(include_audit=True)
    second=asyncio.run(runner.run_ready_node(store.load(state.flow_id),definition,'execute',SimpleNamespace()))
    assert first.event_id==second.event_id
    assert second.flow_state.completed_node_ids==['execute']
    assert len(ledger.recent_summaries(include_audit=True))==1
    assert ledger.verify()['ok']


def test_pdf_rejects_failed_claim_review(tmp_path):
    from partner.events.presentation import pdf_render
    draft=tmp_path/'draft.md';draft.write_text('# Unsupported claim')
    result=pdf_render(SimpleNamespace(), {'upstream':{'claims':{'ok':False}, 'draft':{'path':str(draft)}}})
    assert not result['ok']
    assert not list(tmp_path.glob('*.pdf'))


def test_dead_worker_lock_is_reclaimed_without_ten_minute_wait(tmp_path):
    from partner.runtime.event_worker import EventWorker
    worker=object.__new__(EventWorker)
    worker.lock_dir=tmp_path
    write_json(tmp_path/'job.lock', {'pid':999999999, 'ts':time.time()})
    assert worker._try_acquire_lock('job')
    assert not worker._try_acquire_lock('job')
    worker._lock_held='job'
    worker._release_claim()
    assert not (tmp_path/'job.lock').exists()


def test_background_cancel_stops_real_process(tmp_path):
    import subprocess,sys
    from partner.runtime.background_actions import BackgroundActions, identity
    manager=BackgroundActions(tmp_path)
    target=tmp_path/'late.txt'
    proc=subprocess.Popen([sys.executable,'-c',f"import time; from pathlib import Path; time.sleep(1); Path({str(target)!r}).write_text('bad')"],start_new_session=True)
    write_json(manager.directory/'action_test/task.json', {'task_id':'action_test', 'status':'running',
        'pid':proc.pid,'process_start':identity(proc.pid),'deadline':time.time()+30,'work':str(tmp_path)})
    manager.cancel('action_test')
    proc.wait(timeout=3)
    assert manager.inspect('action_test')['status']=='cancelled'
    assert not target.exists()


def test_copied_artifact_is_not_new_progress(tmp_path):
    from partner.events.project import outcome_verify
    p=tmp_path/'data.json';p.write_text('{"value":1}')
    check=check_file(p)
    result=outcome_verify(SimpleNamespace(), {'intent_contract':{'previous_artifact_hashes':[check['sha256']]},
        'previous':{'business_delta':True,'semantic_output':{'artifact_checks':[check]}}})
    assert not result['business_delta']
    assert not result['semantic_output']['new_content']


def test_pdf_tables_render_and_pass_content_checks(tmp_path):
    from partner.events.presentation import pdf_render,pdf_quality_review
    import fitz
    source=tmp_path/'report.md'
    source.write_text('# 测试报告\n\n' + '这是仅用于排版测试的样例数据，不是科学实验结果。'*6 + '\n\n| 指标 | 数值 |\n|---|---|\n| 样例计数 | **12** |\n')
    rendered=pdf_render(SimpleNamespace(), {'source_path':str(source)})
    assert rendered['ok']
    checked=pdf_quality_review(SimpleNamespace(), {'path':rendered['path']})
    assert checked['ok'],checked
    with fitz.open(rendered['path']) as doc:
        text=''.join(page.get_text() for page in doc)
        assert '12' in text and '**12**' not in text


def test_error_record_is_not_business_data_but_negative_result_is(tmp_path):
    error=tmp_path/'error.json';error.write_text('{"failure_class":"input_unavailable","count":null}')
    negative=tmp_path/'negative.json';negative.write_text('{"hypothesis_supported":false,"observed_count":0}')
    assert not check_file(error)['valid']
    assert check_file(negative)['valid']


def test_transient_cognitive_failure_retries_only_failed_node(tmp_path):
    from partner.event_fabric import EventCatalog, EventDefinition, EventLedger, EventFlowStore, EventFlowController
    from partner.event_fabric.flows import EventFlowDefinition,FlowNode
    from partner.event_fabric.runner import EventFlowRunner
    calls=[]
    def handler(ctx, params):
        calls.append(1)
        if len(calls)==1: raise RuntimeError('model failed: hard timeout')
        return {'ok':True,'summary':'recovered'}
    catalog=EventCatalog();catalog.register(EventDefinition('project.retry','project','test',handler,execution_method='llm'))
    controller=EventFlowController(EventFlowStore(tmp_path));ledger=EventLedger(tmp_path)
    definition=EventFlowDefinition('test','1',(FlowNode('reflect','project.retry'),))
    state=controller.start(definition,catalog_version=catalog.version,task_id='j',project_id='p',instance_id='02')
    runner=EventFlowRunner(catalog=catalog,ledger=ledger,controller=controller)
    first=asyncio.run(runner.run_ready_node(state,definition,'reflect',SimpleNamespace()))
    assert first.output['retry_scheduled'] and not state.failed_node_ids
    assert state.ready_node_ids==['reflect']
    second=asyncio.run(runner.run_ready_node(state,definition,'reflect',SimpleNamespace()))
    assert second.event_id!=first.event_id and state.status=='completed'
    assert len(ledger.recent_summaries(include_audit=True))==2


def test_iteration_receipt_requires_channel_ack_and_records_next_job(tmp_path):
    from partner.runtime.iteration_receipts import write_request_receipts
    from partner.event_fabric import EventLedger, EventSummary
    job={'job_id':'j1','root_event_id':'root','project_id':'p','flow_type':'project_iteration',
         'flow_id':'f1','status':'completed','created_at':'1','request':'measure','attachments':[]}
    write_json(tmp_path/'state/application/jobs/j1.json',job)
    write_json(tmp_path/'state/application/jobs/j2.json',dict(job,job_id='j2',status='queued',created_at='2'))
    write_json(tmp_path/'state/event_flows/f1.json',{'completed_node_ids':['execute','verify'],
        'node_outputs':{'execute':{'outcome':'measured'},'verify':{'business_delta':True,'evidence_refs':['data.csv']}}})
    write_request_receipts(tmp_path,'root')
    path=tmp_path/'state/application/iteration_receipts/j1.json'
    row=json.loads(path.read_text())
    assert not row['delivery_confirmed']
    assert row['next_actions'][0]['status']=='queued'
    assert row['next_actions'][0]['task_id']=='j2'
    ledger=EventLedger(tmp_path)
    event=ledger.create('delivery.channel_ack','delivery',job_id='j1')
    ledger.complete(event,EventSummary(event_id=event.event_id,status='completed',headline='ack'))
    write_request_receipts(tmp_path,'root')
    row=json.loads(path.read_text())
    assert row['delivery_confirmed'] and row['delivery_ack_event_id']==event.event_id


def test_malformed_tool_protocol_is_repaired_not_saved_as_final(tmp_path, monkeypatch):
    replies=iter(['<bash><parameter name="command">echo never</parameter></invoke>',
                  '<bash>echo actual > measured.txt</bash>', 'actual result'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    result=execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')
    assert result=='actual result'
    assert (tmp_path/'measured.txt').read_text().strip()=='actual'
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==1


def test_failed_experiment_can_continue_with_specific_remediation(monkeypatch):
    from partner.events import decision
    monkeypatch.setattr(decision,'call_model',lambda *a,**k:(json.dumps({
        'primary_route':'continue_project','next_event_candidates':['repair protocol then rerun minimal experiment']}),{}))
    result=decision.assess_next(SimpleNamespace(),{'flow_outputs':{'verify':{'business_delta':False}}})
    assert result['semantic_output']['primary_route']=='continue_project'
    assert result['semantic_output']['continuation_kind']=='remediation'
    assert result['semantic_output']['business_delta'] is False


def test_failed_action_terminal_runs_verification_without_becoming_success(tmp_path):
    from partner.event_fabric import EventCatalog, EventDefinition, EventLedger, EventFlowStore, EventFlowController
    from partner.event_fabric.flows import EventFlowDefinition, FlowNode
    from partner.event_fabric.runner import EventFlowRunner
    catalog=EventCatalog()
    catalog.register(EventDefinition('project.fail','project','fail',lambda c,p:{'ok':False,'error':'actual command failed'}))
    seen=[]
    def verify(c,p):
        seen.append(p['previous'])
        return {'ok':True,'business_delta':False,'summary':'failure inspected'}
    catalog.register(EventDefinition('project.inspect_failure','project','inspect',verify))
    definition=EventFlowDefinition('test','1',(
        FlowNode('execute','project.fail',continue_on_failure=True),
        FlowNode('verify','project.inspect_failure',('execute',))))
    store=EventFlowStore(tmp_path);controller=EventFlowController(store);ledger=EventLedger(tmp_path)
    state=controller.start(definition,catalog_version=catalog.version,task_id='j',project_id='p',instance_id='02')
    runner=EventFlowRunner(catalog=catalog,ledger=ledger,controller=controller)
    first=asyncio.run(runner.run_ready_node(state,definition,'execute',SimpleNamespace()))
    assert first.flow_state.failed_node_ids==['execute']
    assert first.flow_state.ready_node_ids==['verify']
    second=asyncio.run(runner.run_ready_node(first.flow_state,definition,'verify',SimpleNamespace()))
    assert not seen[0]['ok'] and seen[0]['error']=='actual command failed'
    assert second.flow_state.status=='completed'
    assert 'execute' not in second.flow_state.completed_node_ids
    assert next(r for r in ledger.recent_summaries(include_audit=True) if r['node_id']=='execute')['status']=='failed'


def test_command_parser_does_not_execute_json_embedded_in_shell():
    raw='<bash>python -c \'print({"command":"never run"})\'</bash>'
    assert DirectAdapter._extract_commands(raw)==['python -c \'print({"command":"never run"})\'']
    assert DirectAdapter._extract_commands('{"tool":"execute_command","arguments":{"command":"echo a\\necho b"}}')==['echo a\necho b']


def test_prior_flow_version_retained_for_recovery():
    from partner.event_flows import build_flow_registry
    registry=build_flow_registry()
    assert registry.get('project_iteration').node('plan').event_type == 'project.plan_propose'
    assert registry.get('project_iteration',version='2.1.0').node('notify').depends_on == ('route',)
    assert registry.get('project_iteration').node('execute').continue_on_failure
    assert not registry.get('project_iteration',version='2.0.0').node('execute').continue_on_failure


def test_background_failure_preserves_real_partial_artifacts(tmp_path, monkeypatch):
    from partner.runtime import background_actions
    from partner.events import project
    folder=tmp_path/'state/event_runtime/background/action_test'
    work=tmp_path/'work';work.mkdir()
    write_json(folder/'input.json',{'ctx':{'workspace':str(tmp_path),'job_id':'j','project_id':'p','instance_id':'02'},
        'params':{'action_work':str(work)},'seconds':10})
    write_json(folder/'task.json',{'status':'running'})
    def partial_then_fail(ctx, params):
        (work/'partial.csv').write_text('sample,value\na,2\n')
        for i in range(34):(work/f'piece_{i}.csv').write_text(f'sample,value\na,{i}\n')
        raise TimeoutError('actual controlled timeout')
    monkeypatch.setattr(project,'action_execute_inline',partial_then_fail)
    background_actions.run(folder)
    result=json.loads((folder/'result.json').read_text())
    assert not result['ok'] and not result['business_delta']
    assert str(work/'partial.csv') in result['files']
    assert 'controlled timeout' in result['error']
    assert result['semantic_output']['partial_artifact_count']==35
    manifest=json.loads(Path(result['semantic_output']['partial_artifact_index']).read_text())
    assert len(manifest['files'])==35 and manifest['not_a_success_receipt']
    assert len(result['semantic_output']['artifact_checks'])==35
    assert all(row['valid'] for row in result['semantic_output']['artifact_checks'])
    assert json.loads((folder/'task.json').read_text())['status']=='failed'


def test_jsonl_checks_count_real_rows_and_reject_truncated_record(tmp_path):
    from partner.runtime.artifact_checks import check_file
    path=tmp_path/'actual.jsonl'
    path.write_text('{"sample":"a","value":2}\n{"sample":"b","value":3}\n')
    result=check_file(path)
    assert result['valid'] and result['rows']==2
    path.write_text(path.read_text()+'{"sample":')
    assert not check_file(path)['valid']


def test_late_completion_cannot_overwrite_background_cancellation(tmp_path, monkeypatch):
    from partner.runtime import background_actions
    from partner.events import project
    folder=tmp_path/'state/event_runtime/background/action_test'
    write_json(folder/'input.json',{'ctx':{'workspace':str(tmp_path),'job_id':'j','project_id':'p','instance_id':'02'},
        'params':{'action_work':str(tmp_path/'work')},'seconds':10})
    write_json(folder/'task.json',{'status':'running'})
    def cancelled_before_return(ctx, params):
        write_json(folder/'task.json',{'status':'cancelled'})
        return {'ok':True}
    monkeypatch.setattr(project,'action_execute_inline',cancelled_before_return)
    background_actions.run(folder)
    assert json.loads((folder/'task.json').read_text())['status']=='cancelled'
    assert not (folder/'result.json').exists()


def test_failed_execution_context_retains_partial_success_with_project_isolation(tmp_path):
    from partner.runtime.execution_context import recent_execution_context
    for jid,project in [('old','target'),('private','other')]:
        work=tmp_path/jid
        write_json(tmp_path/f'state/application/jobs/{jid}.json',{'project_id':project})
        write_json(tmp_path/f'state/event_runtime/background/{jid}/task.json',{
            'task_id':jid,'job_id':jid,'status':'failed','created_at':1,'work':str(work)})
        write_json(work/'.execution/checkpoint.json',{'commands':[
            {'index':0,'command':'measure','exit_code':0,'output':'measured value: 42'}]})
    rows=recent_execution_context(tmp_path,'target','current')
    assert len(rows)==1 and rows[0]['task_id']=='old'
    assert rows[0]['status']=='failed'
    assert rows[0]['command_results'][0]['exit_code']==0
    assert '42' in rows[0]['command_results'][0]['output_tail']


def test_model_turn_limit_is_distinct_from_wall_clock_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:'<bash>echo measured > partial.txt</bash>')
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    with pytest.raises(RuntimeError,match='model-turn budget'):
        execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}',max_turns=1,seconds=30)
    assert (tmp_path/'partial.txt').read_text().strip()=='measured'


def test_empty_model_responses_get_one_compact_executable_rescue(tmp_path, monkeypatch):
    prompts=[]
    replies=iter(['', '<bash>printf \'{"measured": 1}\\n\' > result.json</bash>'])
    monkeypatch.setattr(direct_api,'chat',lambda prompt,*a,**k: prompts.append(prompt) or next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    answer=execute(DirectAdapter(str(tmp_path)),f'已选动作={{"event_type":"paired_audit"}}\n工作目录={tmp_path}',
                   max_turns=1,seconds=30)
    assert json.loads((tmp_path/'result.json').read_text()) == {'measured':1}
    assert '冻结动作=' in prompts[-1] and len(prompts[-1]) < 2000
    assert '【业务产物】' in answer


def test_cognitive_request_respects_event_remaining_budget(tmp_path, monkeypatch):
    from partner.events._llm import call_model
    calls=[]
    monkeypatch.setattr(direct_api,'chat',lambda *a,**kw:calls.append(kw) or 'actual response')
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    ctx=SimpleNamespace(adapter=DirectAdapter(str(tmp_path)),event_deadline=time.monotonic()+5)
    assert call_model(ctx,purpose='check',prompt='input')[0]=='actual response'
    assert 0 < calls[0]['timeout'] <= 3
    ctx.event_deadline=time.monotonic()-1
    with pytest.raises(TimeoutError,match='Event deadline'):
        call_model(ctx,purpose='check',prompt='input')
    assert len(calls)==1


def test_report_repair_is_rechecked_and_original_draft_preserved(tmp_path, monkeypatch):
    from partner.events import presentation
    original=tmp_path/'draft.md';original.write_text('Unsupported improvement')
    replies=iter([
        ('report_claim_verify',json.dumps({'accepted':True,'unsupported_claims':[],'required_edits':['only report measurement']})),
        ('report_claim_repair','# Actual measurement\nThe measured value was 2. [data.csv]'),
        ('report_claim_verify',json.dumps({'accepted':True,'unsupported_claims':[]}))])
    def model(ctx,*,purpose,prompt):
        expected,result=next(replies)
        assert purpose==expected
        return result,{'total_tokens':1}
    monkeypatch.setattr(presentation,'call_model',model)
    result=presentation.claim_verify(SimpleNamespace(),{'flow_outputs':{
        'draft':{'path':str(original),'content':original.read_text()},
        'sources':{'data.csv':'sample,value\na,2'}}})
    assert result['ok'] and len(result['semantic_output']['reviews'])==2
    assert Path(result['path']).read_text().startswith('# Actual measurement')
    assert original.read_text()=='Unsupported improvement'
    assert result['token_usage']['total_tokens']==3


def test_recent_receipt_context_does_not_hide_local_project_documents():
    from partner.events._llm import event_facts
    text=event_facts({'flow_outputs':{'inspect':{'semantic_output':{
        'recent_execution':[{'output':'x'*10000}],
        'attached_evidence':[{'excerpt':'y'*10000}],
        'local_input_context':[{'documents':[{'text':'ROOT_AUDIT_MARKER'}]}]}}}},max_chars=16000)
    assert 'ROOT_AUDIT_MARKER' in text


def test_report_sources_preserve_summary_after_large_arrays_and_external_review(tmp_path):
    from partner.events.presentation import report_sources_collect, _report_source_context
    data=tmp_path/'data.json';data.write_text(json.dumps({'atoms':list(range(1000)),'center':[1,2,3]}))
    review=tmp_path/'audit.md';review.write_text('External review: prepared input needs correction.')
    result=report_sources_collect(SimpleNamespace(),{'intent_contract':{
        'evidence_refs':[str(data)],'context_refs':[str(review)]}})
    rows=json.loads(_report_source_context(result,budget=4000))
    parsed=json.loads(rows[0]['excerpt'])
    assert parsed['center']==[1,2,3]
    assert parsed['atoms']['total_items']==1000
    assert len(parsed['atoms']['items_preview'])==5
    assert rows[1]['role']=='research_method'
    assert 'needs correction' in rows[1]['excerpt']


def test_implementation_review_exposes_fixed_outputs_without_executing_code(tmp_path):
    from partner.runtime.implementation_evidence import inspect_implementations
    code=tmp_path/'candidate.py';code.write_text('CANDIDATES=[1,2,3,4,5,6]\n\ndef generate():\n return CANDIDATES\n\nprint(generate())\nraise RuntimeError("must not run")')
    rows=inspect_implementations([str(code)])
    assert rows[0]['constant_collections'][0]['name']=='CANDIDATES'
    assert rows[0]['constant_collections'][0]['count']==6
    assert 'generate' in rows[0]['calls']


def test_minimax_parameter_envelope_executes_only_command(tmp_path, monkeypatch):
    replies=iter(['<bash>\n<parameter name="command">echo measured > result.txt</parameter>\n<parameter name="deadlineMs">15000</parameter>\n</bash>', 'done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')
    assert (tmp_path/'result.txt').read_text().strip()=='measured'
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==1
    assert not (tmp_path/'parameter').exists()


def test_smiles_artifact_checks_actual_molecules(tmp_path):
    from partner.runtime.artifact_checks import check_file
    p=tmp_path/'generated.smi'
    p.write_text('# generated molecules\nCCO one\nOCC duplicate\nCCN two\n')
    result=check_file(p)
    assert result['valid'] and result['molecules']==3 and result['unique_molecules']==2
    p.write_text('this_is_not_a_molecule fake\n')
    assert not check_file(p)['valid']


def test_verification_exposes_actual_zero_counts_not_file_size(tmp_path):
    from partner.runtime.artifact_checks import check_file
    p=tmp_path/'measurement.json'
    p.write_text(json.dumps({'results':[], 'n_generated':0,'n_docked_ok':0,'best_score':None}))
    result=check_file(p)
    assert result['valid']
    data=json.loads(result['data_preview'])
    assert data['n_generated']==0 and data['n_docked_ok']==0 and data['best_score'] is None


def test_terminal_measurement_survives_long_continuation_context():
    from partner.events._llm import event_facts
    facts=event_facts({'request':'old suggestions '*5000,
        'intent_contract':{'original_request':'measure the real outcome'},
        'flow_outputs':{'execute':{'outcome':'measured'},
            'verify':{'semantic_output':{'evidence':[{'data_preview':'n_generated=0'}]}},
            'inspect':{'semantic_output':{'recent_execution':['old '*5000]}}}},max_chars=16000)
    assert 'n_generated=0' in facts and 'measure the real outcome' in facts


def test_empty_report_sources_do_not_starve_measured_results():
    from partner.events.presentation import _report_source_context
    rows=[{'path':'data.json','excerpt':'x'*1500+'MEASURED_RESULT'}]
    rows += [{'path':f'pose_{i}.pdbqt','excerpt':''} for i in range(40)]
    rows += [{'path':'note.md','excerpt':'short note'}]
    text=_report_source_context({'semantic_output':{'sources':rows}},budget=2000)
    assert 'MEASURED_RESULT' in text
    assert sum(len(row['excerpt']) for row in json.loads(text))<=2000


def test_pdf_outer_markdown_fence_does_not_disable_headings_and_tables(tmp_path):
    import fitz
    from partner.events.presentation import pdf_render
    source=tmp_path/'wrapped.md'
    source.write_text('```markdown\n# Actual report\n\n| Measure | Value |\n|---|---|\n| Count | 40 |\n\nVerified measurement with retained source evidence.\n```')
    result=pdf_render(SimpleNamespace(),{'source_path':str(source)})
    assert result['ok']
    with fitz.open(result['path']) as doc:
        text=''.join(p.get_text() for p in doc)
        assert '# Actual report' not in text and 'Actual report' in text
        assert '| Measure |' not in text and 'Measure' in text
    assert source.read_text().startswith('```markdown')


@pytest.mark.parametrize('current_verified', [True, False])
def test_report_prefers_latest_verified_results_and_indexes_history(tmp_path, current_verified):
    from partner.runtime.event_worker import EventWorker
    from partner.application.models import JobRecord
    (tmp_path/'config').mkdir()
    (tmp_path/'config/partner_config.json').write_text('{"agent":{"backend":"direct"}}')
    worker=EventWorker(tmp_path,'02',shared_mode=True)
    definition=worker.flows.get('project_iteration')
    for index in range(3):
        artifact=tmp_path/f'result_{index}.json'
        artifact.write_text(json.dumps({'measured':index}))
        job=JobRecord(job_id=f'job_{index}',root_event_id='root',flow_type='project_iteration',
                      project_id='test',assigned_instance='02',updated_at=f'2026-01-0{index+1}')
        flow=worker.controller.start(definition,catalog_version=worker.catalog.version,
                                     task_id=job.job_id,project_id='test',instance_id='02')
        flow.node_outputs={'verify':{'business_delta':index<2 or current_verified,
                                      'evidence_refs':[str(artifact)]}}
        worker.store.save(flow);job.flow_id=flow.flow_id;worker._save_job(job)
    worker._maybe_start_report(job)
    reports=[worker._load_job(p) for p in worker.jobs_dir.glob('*.json')]
    report=next(r for r in reports if r.flow_type=='pdf_report')
    assert report.intent_contract['evidence_refs']==[str(tmp_path/f'result_{2 if current_verified else 1}.json')]
    manifest=json.loads(Path(report.intent_contract['context_refs'][-1]).read_text())
    assert len(manifest['files'])==3
    assert sum(r['role']=='primary' for r in manifest['files'])==1


def test_report_review_resumes_completed_review_after_repair_timeout(tmp_path, monkeypatch):
    from partner.events import presentation
    path=tmp_path/'draft.md';path.write_text('# Unsupported claim')
    params={'flow_outputs':{'draft':{'path':str(path),'content':path.read_text()},'sources':{}}}
    calls=[]
    def first(ctx, *, purpose, prompt):
        calls.append(purpose)
        if purpose=='report_claim_repair':raise TimeoutError('Event deadline')
        return json.dumps({'accepted':False,'unsupported_claims':['unsupported'],'required_edits':['remove']}),{}
    monkeypatch.setattr(presentation,'call_model',first)
    with pytest.raises(TimeoutError):presentation.claim_verify(SimpleNamespace(),params)
    assert calls==['report_claim_verify','report_claim_repair']
    calls.clear()
    def resumed(ctx, *, purpose, prompt):
        calls.append(purpose)
        return ('# Measured result' if purpose=='report_claim_repair' else json.dumps({'accepted':True,'unsupported_claims':[]})),{}
    monkeypatch.setattr(presentation,'call_model',resumed)
    result=presentation.claim_verify(SimpleNamespace(),params)
    assert result['ok'] and calls==['report_claim_repair','report_claim_verify']
    assert len(result['semantic_output']['reviews'])==2
    calls.clear()
    assert presentation.claim_verify(SimpleNamespace(),params)['ok']
    assert calls==[]


def test_truncated_cognitive_retry_gets_time_for_larger_output(tmp_path, monkeypatch):
    from partner.events._llm import call_model
    adapter=DirectAdapter(str(tmp_path));calls=[]
    def reply(*a, **kwargs):
        calls.append(kwargs)
        adapter.last_usage={'finish_reason':'length' if len(calls)==1 else 'stop','completion_tokens':8192}
        return 'truncated' if len(calls)==1 else 'complete'
    monkeypatch.setattr(adapter,'chat_once',reply)
    monkeypatch.setattr(time,'sleep',lambda _:None)
    ctx=SimpleNamespace(adapter=adapter,event_deadline=time.monotonic()+300)
    assert call_model(ctx,purpose='report',prompt='evidence')[0]=='complete'
    assert calls[0]['timeout']==120
    # The retry reuses the remaining event deadline (300s cap for deep calls),
    # not a fixed 180s -- since f43c903 the deep/retry budget was raised.
    assert calls[1]['max_tokens']==16384
    assert 280 <= calls[1]['timeout'] <= 300


def test_graceful_worker_stop_preserves_next_event_boundary(tmp_path):
    from partner.runtime.event_worker import EventWorker
    worker=EventWorker.__new__(EventWorker);worker._stopping=False
    calls=[]
    async def checkpoint(job):
        calls.append('completed_event');worker.stop();return True
    worker.run_job_checkpoint=checkpoint
    job=SimpleNamespace(status='running')
    asyncio.run(worker._run_job_to_terminal(job))
    assert calls==['completed_event'] and job.status=='running'


def test_paused_job_does_not_run_next_event_inside_claim():
    from partner.runtime.event_worker import EventWorker
    worker=EventWorker.__new__(EventWorker);worker._stopping=False
    calls=[]
    async def checkpoint(job):
        calls.append('pause_applied');job.status='paused';return True
    worker.run_job_checkpoint=checkpoint
    job=SimpleNamespace(status='running')
    asyncio.run(worker._run_job_to_terminal(job))
    assert calls==['pause_applied'] and job.status=='paused'


def test_corrected_pdf_delivery_labels_replacement_and_uses_reviewed_title(tmp_path):
    from partner.events.delivery import send_pdf
    pdf=tmp_path/'report.pdf';pdf.write_bytes(b'transport fixture, not PDF quality validation')
    draft=tmp_path/'reviewed.md';draft.write_text('# Verified corrected title\n')
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='correction',instance_id='02',sender_id='fixture')
    result=send_pdf(ctx,{'pdf_path':str(pdf),'origin_instance':'02',
        'intent_contract':{'supersedes_report':'prior'},
        'flow_outputs':{'claims':{'path':str(draft)}}})
    payload=json.loads(Path(result['receipt']['path']).read_text())
    assert 'Verified corrected title' in payload['content']
    assert '更正版' in payload['content'] and not payload['text_delivered']
    expected=__import__('hashlib').sha256(pdf.read_bytes()).hexdigest()
    assert result['pdf_sha256']==expected==payload['pdf_sha256']
    assert result['pdf_size_bytes']==payload['pdf_size_bytes']==pdf.stat().st_size


def test_report_revision_uses_existing_draft_feedback_and_required_recheck(tmp_path, monkeypatch):
    from partner.events import presentation
    from partner.event_flows import build_flow_registry
    old=tmp_path/'old.md';old.write_text('# Prior report\nA measured value is 2.\n')
    prompts=[]
    def reply(ctx, *, purpose, prompt):
        prompts.append(prompt);return '# Corrected report\nA measured value is 2; cause is unknown.',{}
    monkeypatch.setattr(presentation,'call_model',reply)
    ctx=SimpleNamespace(working_dir=str(tmp_path/'revision'))
    result=presentation.report_draft(ctx,{'intent_contract':{'revision_source':str(old),
        'review_feedback':'Remove unsupported causality','supersedes_report':'old_job'}})
    assert 'A measured value is 2.' in prompts[0] and 'Remove unsupported causality' in prompts[0]
    assert old.read_text().startswith('# Prior report') and Path(result['path']).is_file()
    flow=build_flow_registry().get('pdf_report_revision')
    assert not flow.node('claims').optional
    assert flow.node('render').depends_on==('claims','draft')
    with pytest.raises(ValueError,match='existing draft'):
        presentation.report_draft(ctx,{'intent_contract':{'revision_source':str(tmp_path/'missing.md')}})


def test_large_event_record_does_not_reset_hash_chain(tmp_path):
    from partner.event_fabric import EventLedger
    path=tmp_path/'ledger.jsonl'
    EventLedger._append(path,{'content':'actual large artifact summary '*10000})
    EventLedger._append(path,{'content':'next event'})
    assert EventLedger.verify_chain(path)['ok']
    with path.open('a') as f:f.write('corrupt tail\n')
    before=path.read_bytes()
    with pytest.raises(ValueError):EventLedger._append(path,{'content':'must not silently reset'})
    assert path.read_bytes()==before


def test_pdf_preserves_negative_scores_and_coordinates(tmp_path):
    from partner.events.presentation import pdf_render,pdf_quality_review
    import fitz
    source=tmp_path/'scores.md';source.write_text('# Measurements\n\nThe measured score was −6.307 kcal/mol, center −47.397.\n\n'+'Measured values retain their signs and do not establish a functional effect. '*3)
    result=pdf_render(SimpleNamespace(),{'source_path':str(source)})
    with fitz.open(result['path']) as pdf:text=''.join(p.get_text() for p in pdf)
    assert '-6.307' in text and '-47.397' in text and '\x00' not in text
    assert pdf_quality_review(SimpleNamespace(),{'path':result['path']})['ok']
    assert '−6.307' in source.read_text()


def test_pdf_quality_rejects_missing_glyphs(tmp_path):
    from partner.events.presentation import pdf_quality_review
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas
    font=Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')
    if not font.exists():pytest.skip('CJK font fixture unavailable')
    pdfmetrics.registerFont(TTFont('MissingMinusFixture',str(font),subfontIndex=0))
    p=tmp_path/'broken.pdf';c=Canvas(str(p));c.setFont('MissingMinusFixture',10)
    for i in range(5):c.drawString(40,700-i*20,'Actual measurement −6.307; this negative sign must remain visible.')
    c.save()
    assert not pdf_quality_review(SimpleNamespace(),{'path':str(p)})['ok']


def test_report_reissue_copies_source_then_rechecks_without_overwriting(tmp_path, monkeypatch):
    from partner.events import presentation
    source=tmp_path/'old'/'report.md';source.parent.mkdir();source.write_text('# Actual prior report\nMeasured −2.')
    calls=[]
    def review(ctx, *, purpose, prompt):
        calls.append(purpose);return json.dumps({'accepted':True,'unsupported_claims':[]}),{}
    monkeypatch.setattr(presentation,'call_model',review)
    result=presentation.claim_verify(SimpleNamespace(working_dir=str(tmp_path/'new')),
        {'intent_contract':{'reissue_source':str(source)}})
    assert result['ok'] and calls==['report_claim_verify']
    assert Path(result['path'])!=source and Path(result['path']).read_text()==source.read_text()


def test_plan_only_reply_cannot_finish_an_execution_event(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from partner.runtime.action_execution import execute
    from partner.adapters import direct_api
    import pytest,json
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:'我先读取目录，再运行实验。')
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    adapter=SimpleNamespace(workspace=str(tmp_path),_extract_commands=lambda _:[])
    with pytest.raises(RuntimeError,match='no executable commands'):
        execute(adapter,'工作目录='+str(tmp_path),seconds=30)
    saved=json.loads((tmp_path/'.execution/checkpoint.json').read_text())
    assert saved['state']!='completed' and not saved['commands']


def test_pdf_status_symbols_preserve_readable_meaning(tmp_path):
    from partner.events.presentation import pdf_render,pdf_quality_review
    import fitz
    p=tmp_path/'status.md';p.write_text('# 检查结果\n\n|文件|存在|\n|---|---|\n|真实文件|✅|\n|缺失文件|❌|\n\n'+'此表只说明输入文件检查结果，不代表计算已经完成或科研假设已经成立。'*5)
    r=pdf_render(SimpleNamespace(),{'source_path':str(p)})
    with fitz.open(r['path']) as d:text=''.join(page.get_text() for page in d)
    assert '是' in text and '否' in text and '\x00' not in text
    assert pdf_quality_review(SimpleNamespace(),{'path':r['path']})['ok']
    assert '✅' in p.read_text()


def test_pdf_math_indices_and_escaped_table_pipes(tmp_path):
    from partner.events.presentation import pdf_render,pdf_quality_review
    import fitz
    p=tmp_path/'math.md';original='# 数值误差报告\n\n|方法|指标|值|\n|---|---|---|\n|Verlet|\\|E/E₀ - 1\\||0.001|\n\n'+'使用相同初始条件与相同结束时间比较误差，不将数值实验等同于蛋白质分子动力学。'*5
    p.write_text(original)
    r=pdf_render(SimpleNamespace(),{'source_path':str(p)})
    with fitz.open(r['path']) as d:text=''.join(page.get_text() for page in d)
    assert '\x00' not in text and '0.001' in text and '|E/E' in text
    assert pdf_quality_review(SimpleNamespace(),{'path':r['path']})['ok']
    assert p.read_text()==original


def test_report_reads_text_logs_and_raw_code_instead_of_existence_only(tmp_path):
    from partner.events.presentation import report_sources_collect
    log=tmp_path/'run.log';log.write_text('18 passed in 1.31s')
    raw=tmp_path/'source.raw';raw.write_text('def shield(arg):\n    return outer\n')
    binary=tmp_path/'binary.raw';binary.write_bytes(b'\x00\xff')
    rows=report_sources_collect(SimpleNamespace(),{'evidence_refs':[str(log),str(raw),str(binary)]})['semantic_output']['sources']
    assert '18 passed' in rows[0]['excerpt'] and 'def shield' in rows[1]['excerpt']
    assert not rows[2]['excerpt']


def test_revision_keeps_previous_report_evidence_after_feedback_only_parent(tmp_path):
    from partner.runtime.event_worker import EventWorker
    from partner.application.models import JobRecord
    (tmp_path/'config').mkdir();(tmp_path/'config/partner_config.json').write_text('{"agent":{"backend":"direct"}}')
    worker=EventWorker(tmp_path,'05',shared_mode=True)
    proof=tmp_path/'baseline_receipt.json';proof.write_text('{"measured":1}')
    old=JobRecord(job_id='old_report',root_event_id='root',flow_type='pdf_report',project_id='p',assigned_instance='05',intent_contract={'evidence_refs':[str(proof)]})
    worker._save_job(old)
    parent=JobRecord(job_id='parent',root_event_id='root',flow_type='project_iteration',project_id='p',assigned_instance='05')
    f=worker.controller.start(worker.flows.get('project_iteration'),catalog_version=worker.catalog.version,task_id='parent',project_id='p',instance_id='05')
    parent.flow_id=f.flow_id;worker._save_job(parent)
    worker._maybe_start_report(parent,supersedes_report='old_report',revision_source='original.md',review_feedback='fix one sentence')
    report=next(worker._load_job(p) for p in worker.jobs_dir.glob('*.json') if p.stem not in {'parent','old_report'})
    assert str(proof) in report.intent_contract['evidence_refs']


def test_message_rewrite_requires_its_own_successful_review(monkeypatch):
    from partner.events import presentation
    replies=iter([{'accepted':False,'problems':['wrong meaning'],'revised_message':'Corrected explanation'}, {'accepted':True,'problems':[],'revised_message':''}]);prompts=[]
    def call(ctx,*,purpose,prompt):
        if purpose == 'message_factcheck':
            return json.dumps({'unsupported_claims':[]}),{}
        prompts.append(prompt);return json.dumps(next(replies)),{'total_tokens':1}
    monkeypatch.setattr(presentation,'call_model',call)
    r=presentation.message_critic(SimpleNamespace(),{'request':'original question','flow_outputs':{'answer':{'answer':'draft'}},'message':'wrong explanation'})
    assert r['ok'] and r['message']=='Corrected explanation' and len(prompts)==2
    assert 'Corrected explanation' in prompts[-1] and r['token_usage']['total_tokens']==2


def test_repeated_unaccepted_message_is_not_deliverable(monkeypatch):
    from partner.events import presentation
    monkeypatch.setattr(presentation,'call_model',lambda *a,**kw:(json.dumps({'accepted':False,'problems':['unsupported claim'],'revised_message':'still unsupported'}),{}))
    r=presentation.message_critic(SimpleNamespace(),{'request':'question','message':'draft'})
    assert not r['ok'] and r['status']=='failed'
    assert 'still unsupported' in r['message']


def test_direct_answer_composition_does_not_regenerate_unverified_facts(monkeypatch):
    from partner.events import presentation
    monkeypatch.setattr(presentation,'call_model',lambda *a,**kw:pytest.fail('must retain actual answer for review'))
    r=presentation.message_compose(SimpleNamespace(),{'flow_outputs':{'answer':{'answer':'A real model answer'}}})
    assert r['message']=='A real model answer'


def test_new_revision_evidence_does_not_renumber_existing_sources(tmp_path):
    from partner.events.presentation import report_sources_collect
    old=tmp_path/'original.json';old.write_text('{"measured":1}')
    new=tmp_path/'review.json';new.write_text('{"checked":true}')
    rows=report_sources_collect(SimpleNamespace(),{'intent_contract':{'evidence_refs':[str(new),str(old)],'evidence_ids':{str(old):'E01'}}})['semantic_output']['sources']
    assert {Path(r['path']).name:r['evidence_id'] for r in rows}=={'original.json':'E01','review.json':'E02'}


def test_report_evidence_index_must_match_actual_source_ids():
    from partner.events.presentation import _citation_errors
    sources={'semantic_output':{'sources':[{'evidence_id':'E01','path':'/actual/audit.json'},{'evidence_id':'E02','path':'/actual/measurement.json'}]}}
    errors=_citation_errors('- [E01] `measurement.json` — values\nClaim [E03]',sources)
    assert len(errors)==2 and any('unknown' in x for x in errors) and any('audit.json' in x for x in errors)
    assert not _citation_errors('| E02 | `measurement.json` | values |',sources)


@pytest.mark.parametrize('route,expected_children', [('continue_project',1),('waiting',0),('complete',0)])
def test_new_project_continues_only_from_actual_selector_decision(tmp_path, route, expected_children):
    from partner.runtime.event_worker import EventWorker
    from partner.application.models import JobRecord
    worker=EventWorker(tmp_path,'02',shared_mode=True)
    definition=worker.flows.get('new_project')
    flow=worker.controller.start(definition,catalog_version=worker.catalog.version,
        task_id='new',project_id='example',instance_id='02')
    flow.selected_route=route
    flow.node_outputs={'init':{'files':['brief.md']},'continuation':{'semantic_output':{'next_goal':'run actual requested calculation'}}}
    worker.store.save(flow)
    job=JobRecord(job_id='new',status='completed',flow_id=flow.flow_id,flow_type='new_project',
        project_id='example',request='create project and calculate',root_event_id='original',
        origin_instance='02',assigned_instance='02',intake_instance_id='02',report_policy='none')
    worker._save_job(job)
    worker._maybe_continue_iteration(job)
    children=[worker._load_job(p) for p in worker.jobs_dir.glob('*.json') if p.stem!='new']
    assert len(children)==expected_children
    if children:
        child=children[0]
        assert child.flow_type=='project_iteration' and child.root_event_id=='original'
        assert child.intake_instance_id=='02' and child.status=='queued'
        assert 'brief.md' in child.request and 'run actual requested calculation' in child.request
        assert child.intent_contract['original_request']==job.request


def test_pinned_new_project_graph_retains_old_node_ids():
    from partner.event_flows import build_flow_registry
    registry=build_flow_registry()
    old=registry.get('new_project',version='1.0.0')
    assert len(old.nodes)==11
    assert next(n for n in old.nodes if n.node_id=='route').event_type=='delivery.channel_route'
    assert next(n for n in old.nodes if n.node_id=='notify').depends_on==('init',)
    new=registry.get('new_project')
    assert new.version=='1.2.0'
    assert next(n for n in new.nodes if n.node_id=='route').event_type=='selector.assess_next'


def test_rejected_candidate_no_longer_advertises_production_effective(tmp_path):
    from partner.governance.candidate_skills import project_candidate_decision
    root=tmp_path/'share/mind/governance/experience_guided_policy/candidate_skills'
    root.mkdir(parents=True)
    (root/'retired.json').write_text(json.dumps({'version':5,'status':'promoted','production_effective':True}))
    row=project_candidate_decision(str(tmp_path),'retired',experiment_id='audit',decision='rejected',
        criteria_results={},metrics_before={},metrics_after={},policy_event_id='policy-event')
    assert row['status']=='rejected' and row['production_effective'] is False
    assert row['version']==6 and row['shadow_evidence']['policy_event_id']=='policy-event'
    assert (root/'revisions.jsonl').exists()


def test_message_style_approval_cannot_override_failed_fact_audit(monkeypatch):
    from partner.events import presentation
    def call(ctx,*,purpose,prompt):
        if purpose=='message_factcheck':return json.dumps({'unsupported_claims':['unprovided processing rule']}),{}
        return json.dumps({'accepted':True,'problems':[],'revised_message':''}),{}
    monkeypatch.setattr(presentation,'call_model',call)
    r=presentation.message_critic(SimpleNamespace(),{'request':'compare record counts',
        'flow_outputs':{'answer':{'answer':'unprovided processing rule'}},'message':'unprovided processing rule'})
    assert not r['ok'] and r['status']=='failed'
    assert 'unprovided processing rule' in r['message']


def test_pdf_negative_superscript_keeps_exponent(tmp_path):
    from partner.events.presentation import pdf_render,pdf_quality_review
    import fitz
    p=tmp_path/'exponent.md';p.write_text('# 时间偏差核验\n\n相对偏差 1.5101 × 10⁻⁴，即 0.0151%。\n\n'+'绝对偏差需除以总时间才能得到相对偏差，不混淆两种口径。'*6)
    r=pdf_render(SimpleNamespace(),{'source_path':str(p)})
    with fitz.open(r['path']) as d:text=''.join(page.get_text() for page in d)
    assert '\x00' not in text and '-' in text and '4' in text
    assert pdf_quality_review(SimpleNamespace(),{'path':r['path']})['ok']


def test_visual_event_rejects_invalid_image_bytes(tmp_path):
    from partner.events.presentation import visual_generate
    p=tmp_path/'plot.png';p.write_text('a filename is not a real plot')
    r=visual_generate(SimpleNamespace(),{'image_paths':[str(p)]})
    assert not r['ok'] and not r['files'] and r['semantic_output']['invalid_images']


def test_model_approval_cannot_send_tool_call_as_user_message(monkeypatch):
    from partner.events import presentation
    monkeypatch.setattr(presentation,'call_model',lambda *a,**k:(json.dumps({'accepted':True,'problems':[],'revised_message':''}),{}))
    r=presentation.message_critic(SimpleNamespace(),{'request':'run the calculation',
        'message':'{"name":"mcp__adapter__eve","arguments":{"exec":"ls"}}'})
    assert not r['ok'] and r['status']=='failed'


def test_exploration_followed_by_plan_does_not_finish_action(tmp_path,monkeypatch):
    replies=iter(['<bash>pwd</bash>',"I'll now produce the result.",'<bash>echo "{\"measured\": 3}" > result.txt</bash>','实际结果已保存到result.txt'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    answer=execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')
    assert '已保存' in answer and (tmp_path/'result.txt').exists()
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==2


def test_protocol_fragment_never_reaches_shell(tmp_path,monkeypatch):
    replies=iter(['<bash>touch invalid ]<]minimax[>[</bash>','<bash>echo data > result.txt</bash>','done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    assert execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')=='done'
    assert not (tmp_path/'invalid').exists()
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==1


def test_first_round_baseline_guard_blocks_future_stage_commands(tmp_path,monkeypatch):
    replies=iter(['<bash>curl https://example.org/source > early.txt</bash>',
                  '<bash>echo \'{"arm":"baseline","rmse":0.8}\' > baseline.json</bash>',
                  'done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    prompt=(f'工作目录={tmp_path}\n'
            '已选动作={"round_number": 1, "action": "run baseline", '
            '"evidence_contract": {"forbidden_future_round_execution": true}}')
    assert execute(DirectAdapter(str(tmp_path)),prompt)=='done'
    assert not (tmp_path/'early.txt').exists()
    assert (tmp_path/'baseline.json').exists()
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==1


def test_computation_with_head_is_rejected_before_partial_effects(tmp_path,monkeypatch):
    replies=iter(['<bash>touch partial\npython3 -u compute.py 2>&1 | head -40</bash>',
                  '<bash>echo measured > result.txt</bash>', 'done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**kw:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    assert execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')=='done'
    assert not (tmp_path/'partial').exists()
    assert (tmp_path/'result.txt').exists()


def test_trailing_tool_envelope_does_not_partially_execute(tmp_path, monkeypatch):
    replies=iter(['<bash>touch invalid\n</parameter></bash>', '<bash>echo data > result.txt</bash>', 'done'])
    monkeypatch.setattr(direct_api,'chat',lambda *a,**k:next(replies))
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    assert execute(DirectAdapter(str(tmp_path)),f'工作目录={tmp_path}')=='done'
    assert not (tmp_path/'invalid').exists()


def test_authorized_feedback_consumed_between_commands_without_replay(tmp_path, monkeypatch):
    feedback=tmp_path/'feedback.json'
    adapter=DirectAdapter(str(tmp_path));adapter.execution_feedback_path=str(feedback)
    calls=[]
    def chat(prompt, **kwargs):
        calls.append(prompt)
        if len(calls)==1:
            write_json(feedback,{'source_kind':'authorized_operator_feedback','instruction':'verify actual coordinates'})
            return '<bash>echo actual > result.txt</bash>'
        assert 'verify actual coordinates' in prompt
        return 'done'
    monkeypatch.setattr(direct_api,'chat',chat)
    monkeypatch.setattr(direct_api,'get_last_usage',lambda:{'finish_reason':'stop'})
    assert execute(adapter,f'工作目录={tmp_path}')=='done'
    assert len(list((tmp_path/'.execution').glob('operator_feedback_*.json')))==1
    assert len(list((tmp_path/'.execution').glob('command_*.json')))==1


def test_model_terminal_timeout_recovers_only_verified_command_artifacts(tmp_path, monkeypatch):
    replies = iter(['<bash>echo \'{"measured": 3}\' > result.json</bash>', '', '', ''])
    monkeypatch.setattr(direct_api, 'chat', lambda *a, **k: next(replies))
    monkeypatch.setattr(direct_api, 'get_last_usage', lambda: {'finish_reason': 'stop'})
    answer = execute(DirectAdapter(str(tmp_path)), f'工作目录={tmp_path}',
                     seconds=5, max_turns=2)
    assert '运行器依据成功命令回执和可解析数据产物恢复执行终态' in answer
    checkpoint = json.loads((tmp_path/'.execution/checkpoint.json').read_text())
    assert checkpoint['state'] == 'completed'
    assert checkpoint['completion_source'] == 'command_artifact_recovery'
    assert checkpoint['verified_artifacts'][0]['path'].endswith('result.json')


def test_model_terminal_timeout_does_not_promote_supporting_text(tmp_path, monkeypatch):
    replies = iter(['<bash>echo narrative > note.txt</bash>', '', '', ''])
    monkeypatch.setattr(direct_api, 'chat', lambda *a, **k: next(replies))
    monkeypatch.setattr(direct_api, 'get_last_usage', lambda: {'finish_reason': 'stop'})
    with pytest.raises((RuntimeError, TimeoutError), match='budget exhausted|deadline exhausted'):
        execute(DirectAdapter(str(tmp_path)), f'工作目录={tmp_path}',
                seconds=5, max_turns=2)
    checkpoint = json.loads((tmp_path/'.execution/checkpoint.json').read_text())
    assert checkpoint['state'] == 'budget_exhausted'


def test_progress_review_cannot_approve_opaque_video_id_and_storage_jargon(monkeypatch):
    from partner.events import presentation
    monkeypatch.setattr(presentation,'call_model',lambda *a,**kw:(json.dumps({'accepted':True,'problems':[],'revised_message':'','unsupported_claims':[]}),{}))
    result=presentation.message_critic(SimpleNamespace(),{'request':'continue learning videos',
        'message':'抖音视频（7477616950231846156）采到三帧，已用截图和DOM留痕。落盘文件带校验指纹。'})
    assert not result['ok'] and result['status']=='failed'


def test_last_critic_rewrite_gets_final_fact_check_and_can_degrade_pass(monkeypatch):
    from partner.events import presentation
    critic_calls=[]; fact_calls=[]
    def model(ctx, *, purpose, prompt):
        if purpose == 'message_factcheck':
            fact_calls.append(prompt)
            unsupported = [] if len(fact_calls) == 4 else ['remove unsupported detail']
            return json.dumps({'unsupported_claims':unsupported}), {}
        critic_calls.append(prompt)
        revisions=['第二稿仍有问题','第三稿仍有问题','项目结果已由独立产物验证。']
        return json.dumps({'accepted':False,'problems':['revise'],
                           'revised_message':revisions[len(critic_calls)-1]}), {}
    monkeypatch.setattr(presentation,'call_model',model)
    result=presentation.message_critic(SimpleNamespace(),{
        'request':'report result','message':'第一稿有问题','flow_outputs':{}})
    assert result['ok'] and result['format_degraded']
    assert result['message']=='项目结果已由独立产物验证。'
    assert len(fact_calls)==4


def test_final_delivery_uses_final_critic_instead_of_failed_stage_critic(tmp_path):
    from partner.events.delivery import send_text
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='j',instance_id='02',channel='local')
    outputs={'message_critic':{'ok':False,'message':''},
             'final_critic':{'ok':True,'message':'最终审计结果'},
             'final_deduplicate':{'ok':True,'message':'最终审计结果'}}
    result=send_text(ctx,{'previous':outputs['final_deduplicate'],
        'flow_outputs':outputs,'intent_contract':{'execution_constraints':{
            'evolution_cycle':True}},'channel':'local'})
    assert result['ok'] and result['delivered']
    assert result['message']=='最终审计结果'


def test_final_compose_uses_verified_cycle_settlement_without_rewrite(monkeypatch):
    from partner.events import presentation
    monkeypatch.setattr(presentation,'call_model',lambda *a,**k: (_ for _ in ()).throw(
        AssertionError('verified final settlement must not be rewritten')))
    message='本轮 Partner 自进化完成，补丁已通过生产验证。'
    out=presentation.message_compose(SimpleNamespace(),{
        'node_id':'final_compose','flow_outputs':{'final_summary':{
            'status':'completed','semantic_output':{'message':message,'evidence_verified':True}}}})
    assert out['ok'] and out['message']==message


def test_report_critic_fallback_accepts_render_top_level_path(tmp_path, monkeypatch):
    from partner.events import presentation
    pdf=tmp_path/'report.pdf'; pdf.write_bytes(b'%PDF-1.4\n')
    def reject(_ctx, *, purpose, prompt):
        if purpose=='message_factcheck':
            return json.dumps({'unsupported_claims':['stale report wording']}),{}
        return json.dumps({'accepted':False,'problems':['revise'],
                           'revised_message':'报告仍在生成。'}),{}
    monkeypatch.setattr(presentation,'call_model',reject)
    out=presentation.message_critic(SimpleNamespace(),{
        'node_id':'message_critic','message':'报告仍在生成。','flow_outputs':{
            'render':{'status':'completed','path':str(pdf)},
            'quality':{'status':'completed'},'summaries':{'status':'completed'}}})
    assert out['ok'] and out['semantic_output']['receipt_derived_fallback'] is True


def test_fresh_first_round_rejects_artifact_that_cites_another_job(tmp_path):
    from partner.events.project import outcome_verify
    artifact=tmp_path/'candidate.json'
    artifact.write_text(json.dumps({'value':1,
        'source':'/state/event_runtime/work/job_old123/flow_x/data.csv'}))
    checked=check_file(artifact)
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='job_current')
    result=outcome_verify(ctx,{'previous':{'business_delta':True,
        'files':[str(artifact)],'semantic_output':{'artifact_checks':[checked]}},
        'intent_contract':{'round_number':1,
            'original_request':'第一轮生成基线，后一轮建立候选'}})
    assert result['business_delta'] is False
    assert result['semantic_output']['provenance_violations']==['job_old123']


def test_whole_workspace_recursive_scans_are_rejected_but_project_scans_are_allowed(tmp_path):
    from partner.runtime.action_execution import _unbounded_workspace_scan

    workspace = str(tmp_path / 'partner_workspace')
    project = workspace + '/share/projects/molecular_generation'
    assert _unbounded_workspace_scan(
        f"python3 -c \"import os; list(os.walk('{workspace}'))\"", workspace)
    assert _unbounded_workspace_scan(
        f"python3 -c \"import glob; glob.glob('{workspace}/**/*.csv', recursive=True)\"", workspace)
    assert _unbounded_workspace_scan(f"find {workspace} -type f", workspace)
    assert not _unbounded_workspace_scan(f"find {project} -maxdepth 3 -type f", workspace)
