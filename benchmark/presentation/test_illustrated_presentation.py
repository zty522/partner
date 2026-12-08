"""Behavioral checks for real figure assets, inline PDF and partial channel ACK."""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from partner.presentation.figures import render, verify_asset
from partner.events.presentation import pdf_render,pdf_quality_review


def plan(**kw):
    return dict(id='F01',kind='csv_line',title='轨迹',caption='原始CSV：无量纲位置随时间的变化。',required=True,x='time',y='x',**kw)


def test_plot_changes_with_data_and_rejects_stale_provenance(tmp_path):
    source=tmp_path/'trace.csv'; source.write_text('time,x\n0,1\n1,2\n2,3\n')
    a=render(plan(source_refs=[str(source)]),tmp_path/'plots',[source])
    assert a['measured']['series'][0]['y_max']==3
    assert render(plan(source_refs=[str(source)]),tmp_path/'plots',[source])['sha256']==a['sha256']
    source.write_text('time,x\n0,1\n1,4\n2,9\n')
    with pytest.raises(ValueError,match='source changed'): verify_asset(a)
    b=render(plan(source_refs=[str(source)]),tmp_path/'plots',[source])
    assert b['measured']['series'][0]['y_max']==9 and b['sha256']!=a['sha256']


def test_required_figure_inline_and_pdf_contains_it(tmp_path):
    source=tmp_path/'trace.csv';source.write_text('time,x\n0,1\n1,2\n')
    a=render(plan(source_refs=[str(source)]),tmp_path/'plots',[source])
    md=tmp_path/'报告.md';md.write_text('# 位置变化\n\n位置从1变为2，来自实际CSV。\n\n[[figure:F01]]\n\n'+('这是无量纲数据，图是输入CSV的真实绘制；该片段没有提供更长时间下的运动规律。'*5))
    outputs={'visuals':{'semantic_output':{'images':[a]}}}
    params={'source_path':str(md),'flow_outputs':outputs}
    result=pdf_render(SimpleNamespace(),params)
    assert result['ok'] and result['embedded_figure_ids']==['F01']
    quality=pdf_quality_review(None,{'previous':result,'flow_outputs':outputs})
    assert quality['ok'] and quality['semantic_output']['image_count']==1
    md.write_text('# 缺图报告\n只有文字，不该通过。')
    # 2026-11-04 断言更新：缺图报告有意降级为纯文字 PDF（visual_plan 设计
    # "must never abort the whole report"），pdf_render ok=True 且无嵌入图。
    degraded=pdf_render(None,params)
    assert degraded['ok'] and (degraded['semantic_output'].get('embedded_figure_ids') or [])==[]


def test_pdf_drops_evidence_index_section(tmp_path):
    """User readability: the delivered PDF must not render an evidence index.
    The old behavior compacted the index into two columns; the user asked to
    drop the appendix entirely (provenance stays in machine records)."""
    import fitz
    refs='\n'.join(f'- [E{i:02d}] evidence_file_{i:02d}.json' for i in range(1,41))
    md=tmp_path/'证据报告.md'
    md.write_text('# 冻结实验结果\n\n## 核心结论\n\n候选在冻结协议下改善指标。\n\n'
                  '## 方法与局限\n\n同一输入、同一评价器；结果不能外推。\n\n## 证据索引\n\n'+refs)
    result=pdf_render(SimpleNamespace(),{'source_path':str(md),'flow_outputs':{}})
    assert result['ok']
    with fitz.open(result['path']) as document:
        assert len(document)<=2
        text='\n'.join(page.get_text() for page in document)
    assert 'E01' not in text and 'E40' not in text and '证据索引' not in text


def test_regression_evidence_report_adds_paired_bootstrap_uncertainty(tmp_path):
    from partner.events.presentation import _regression_evidence_report
    baseline={"test_rmse":1.0,"train_rmse":.8,"validation_rmse":.9,
              "model_type":"Ridge","features_used":["x1"],"data_sha256":"same",
              "train_samples":30,"validation_samples":10,"test_samples":20,"seed":7}
    candidate={**baseline,"test_rmse":.7,"train_rmse":.6,"validation_rmse":.65,
               "features_used":["x1","x2"],"split_consistency":"exact_reuse_of_round_one_split"}
    before=[];after=[]
    for i in range(20):
        before.append({"sample_id":str(i),"y_true":float(i),"y_pred":float(i)+1})
        after.append({"sample_id":str(i),"y_true":float(i),"y_pred":float(i)+.5})
    values={"baseline_metrics.json":baseline,"comparison.json":candidate,
            "baseline_test_predictions.json":before,"candidate_test_predictions.json":after}
    rows=[]
    for index,(name,value) in enumerate(values.items(),1):
        path=tmp_path/name;path.write_text(json.dumps(value));rows.append({
            "path":str(path),"exists":True,"evidence_id":f"E{index:02d}"})
    report=_regression_evidence_report(rows,{}, {})
    assert "1000 次" in report and "95%" in report and "不确定性与稳健性" in report


def test_figure_inputs_must_be_verified_and_test_groups_match(tmp_path):
    p=tmp_path/'x.csv';p.write_text('time,x\n0,1\n1,2\n')
    with pytest.raises(ValueError,match='collected evidence'): render(plan(source_refs=[str(p)]),tmp_path,[])
    paths=[]
    for n in ('before','after'):
        p=tmp_path/(n+'.json');p.write_text(json.dumps({'executed':True,'cases':[{'class':'x','name':n}]}));paths.append(p)
    with pytest.raises(ValueError,match='test sets differ'):
        render({'id':'F01','kind':'test_matrix','source_refs':list(map(str,paths))},tmp_path,paths)


def test_notification_false_skips_entire_send_suffix(tmp_path):
    from partner.event_fabric.flows import EventFlowStore,EventFlowController
    from partner.event_flows import build_flow_registry
    definition=build_flow_registry().get('message_delivery');controller=EventFlowController(EventFlowStore(tmp_path))
    state=controller.start(definition,catalog_version='test',task_id='t',project_id='p',instance_id='01')
    state.node_outputs['decide']={'notify':False}
    controller.mark_terminal(state,definition,'decide',event_id='e',summary={'status':'completed'})
    assert state.status=='completed' and 'send' in state.skipped_node_ids and not state.ready_node_ids


def test_historical_report_graph_is_retained():
    from partner.event_flows import build_flow_registry
    r=build_flow_registry()
    assert r.get('pdf_report',version='1.0.0').node('visuals').event_type=='presentation.visual_generate'
    assert r.get('pdf_report').node('visuals').event_type=='visualization.render'
    # 2026-11-04 断言更新：flow 2.2.0 重构后无 claims 节点（职责并入
    # draft/finalize/verify），交付必达门改为 send/verify 不可选。
    assert not r.get('pdf_report').node('send').optional
    assert not r.get('pdf_report').node('verify').optional


def test_every_registered_event_series_can_be_recorded(tmp_path):
    from partner.event_fabric import build_catalog,EventLedger
    catalog=build_catalog();ledger=EventLedger(tmp_path)
    for name in catalog.names():
        definition=catalog.get(name)
        assert ledger.create(name,definition.series).event_type==name


def test_unacknowledged_text_does_not_suppress_delivery(tmp_path):
    from partner.events.presentation import message_deduplicate
    (tmp_path/'state').mkdir()
    (tmp_path/'state/qq_chat_history.jsonl').write_text(json.dumps({'role':'assistant','content':'同一个结论'})+'\n')
    assert message_deduplicate(SimpleNamespace(instance_workspace=tmp_path,channel='qq'),{'message':'同一个结论'})['should_send']


def test_semantic_dedup_is_scoped_to_acknowledged_request(tmp_path):
    from partner.presentation.notifications import already_acknowledged
    folder=tmp_path/'state/application/outbound/02';folder.mkdir(parents=True)
    identity={'origin':'02','purpose':'progress','fact_fingerprint':'same-real-data','project_id':'p','request_scope':'r1'}
    (folder/'j.sent').write_text(json.dumps({'to_user':'recipient','text_delivered':True,'notification_identity':identity}))
    ctx=SimpleNamespace(workspace=tmp_path,sender_id='recipient')
    assert already_acknowledged(ctx,{},identity)
    assert not already_acknowledged(ctx,{},dict(identity,request_scope='r2'))
    assert not already_acknowledged(ctx,{},dict(identity,purpose='final'))


def test_pending_coalescing_retains_corrections(tmp_path):
    from partner.presentation.notifications import stale_progress
    identity={'origin':'01','purpose':'progress','project_id':'p','request_scope':'r'}
    old={'to_user':'u','created_at':'2026-01-01T01:00:00','notification_identity':identity}
    (tmp_path/'new.json').write_text(json.dumps(dict(old,created_at='2026-01-01T02:00:00')))
    assert stale_progress(tmp_path/'old.json',old)
    assert not stale_progress(tmp_path/'old.json',dict(old,notification_identity=dict(identity,purpose='correction')))


def test_discovery_follows_explicit_data_reference_without_directory_crawl(tmp_path):
    from partner.presentation.sources import expand
    data=tmp_path/'trajectory.csv';data.write_text('time,x\n0,1\n1,2')
    secret=tmp_path/'api.json';secret.write_text('{}')
    unrelated=tmp_path/'unrelated.csv';unrelated.write_text('unrelated')
    receipt=tmp_path/'receipt.json';receipt.write_text(json.dumps({'trajectory':str(data),'config':str(secret)}))
    actual=expand([receipt])
    assert str(data) in actual and str(secret) not in actual and str(unrelated) not in actual


def test_wait_notice_is_disabled_progress_owned_by_lifecycle(tmp_path):
    """Automatic "still running" notices are disabled by design.

    They previously auto-created message_delivery jobs every ~3-15 minutes,
    bypassing publish_gate and the lifecycle throttle and spamming empty
    acknowledgements.  Progress reporting belongs to the lifecycle milestone
    nodes; the LLM publish_gate decides whether a catch-up note is warranted.
    """
    from partner.runtime.wait_notifications import enqueue_if_due
    from partner.runtime.event_worker import EventWorker
    from partner.event_flows import build_flow_registry
    from partner.event_fabric import EventFlowStore,EventFlowController
    from partner.application.models import JobRecord
    from partner.events.presentation import notification_decide
    from partner.runtime.action_execution import write_json
    store=EventFlowStore(tmp_path); jobs=tmp_path/'state/application/jobs';jobs.mkdir(parents=True)
    saved={}
    worker=SimpleNamespace(root=tmp_path,store=store,controller=EventFlowController(store),flows=build_flow_registry(),catalog=SimpleNamespace(version='test'),jobs_dir=jobs,_load_job=lambda p:saved.get(p.stem))
    worker._enqueue_followup=lambda j:saved.update({j.job_id:j})
    job=JobRecord(job_id='parent',project_id='p',request='真实任务',channel='qq',sender_id='u',intake_instance_id='01',origin_instance='01',root_event_id='r',flow_type='project_iteration')
    state=SimpleNamespace(current_event_id='event',ready_node_ids=['execute'])
    assert enqueue_if_due(worker,job,state,now=0) is None
    assert enqueue_if_due(worker,job,state,now=181) is None
    assert enqueue_if_due(worker,job,state,now=500) is None
    write_json(jobs/'parent.json',{'status':'completed'})
    result=notification_decide(SimpleNamespace(workspace=tmp_path),{'intent_contract':{'waiting_for_job':'parent'}})
    assert not result['notify']


def test_continue_without_new_result_does_not_generate_final_message():
    from partner.events.presentation import notification_decide
    result=notification_decide(None,{'flow_outputs':{'route':{'semantic_output':{'primary_route':'continue_project'}}}})
    # 2026-11-04 断言更新：P1a R17 静默修复后 progress 节拍必须可 notify
    # （否则用户 15min 无过程消息），去重由 message_deduplicate 负责。
    assert result['notify'] and result['notification_kind']=='progress'


def test_plan_normalizes_nested_parameters_and_rejects_ligand_as_receptor(tmp_path):
    from partner.presentation.figure_plan import validate
    p=tmp_path/'series.csv';p.write_text('time,x\n0,1\n1,2\n')
    sources=[{'evidence_id':'E01','path':str(p),'exists':True}]
    values,errors=validate([{'id':'F01','kind':'csv_line','source_refs':['E01'],'parameters':{'x':'time','y':'x'}}],sources)
    assert not errors and values[0]['x']=='time' and values[0]['source_refs']==[str(p)]
    _,errors=validate([{'id':'F01','kind':'pdb_structure','source_refs':['E01']}],sources)
    assert errors and 'receptor PDB' in errors[0]


def test_molecular_diversity_is_calculated_from_actual_smiles(tmp_path):
    p=tmp_path/'molecules.json';p.write_text(json.dumps({'candidates':[{'canonical_smiles':s} for s in ['c1ccccc1','Cc1ccccc1','C1CCCCC1']]}))
    a=render({'id':'F01','kind':'molecular_diversity','source_refs':[str(p)]},tmp_path/'figures',[p])
    assert a['measured']['pair_count']==3 and a['measured']['scaffold_count']==2
    assert Path(a['script']).is_file()
    from partner.presentation.figures import digest
    assert digest(a['script'])==a['script_sha256']


def test_report_hard_checks_reject_wrong_video_duration_and_internal_dump():
    from partner.presentation.document import measured_claim_errors,readability_errors
    outputs={'visuals':{'semantic_output':{'images':[{'id':'F01','measured':{'video_duration_seconds':1093.66}}]}}}
    assert measured_claim_errors('# 88分钟看懂视频\n[[figure:F01]]',outputs)
    assert readability_errors('# 结论\nproduction_effective=false，experiment_abcdef1234567890')
    assert not readability_errors('# 结论\n隔离验证已通过，生产状态需另查。')


def test_record_category_preview_and_domain_conflict_guards():
    from partner.runtime.artifact_checks import preview_data
    from partner.presentation.document import semantic_conflicts
    rows=[{'phase':'tick'}]*50+[{'phase':'func_return'}]
    preview=preview_data(rows)
    assert preview['total_items']==51 and preview['category_counts']['phase']=={'tick':50,'func_return':1}
    outputs={'visuals':{'semantic_output':{'images':[{'parameters':{'kind':'experiment_timeline'},'measured':{'groups':{'with':{'function_tick_count':50}}}}]}}}
    assert semantic_conflicts('后台函数跑完51步，三条事件互不触发。',outputs)
    assert not semantic_conflicts('后台函数运行了50步后返回；外层超时会影响取消状态。',outputs)


def test_svg_conversion_is_a_real_readable_asset(tmp_path):
    p=tmp_path/'diagram.svg';p.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="500" height="300"><rect width="500" height="300" fill="white"/><circle cx="250" cy="150" r="90" fill="blue"/></svg>')
    a=render({'id':'F01','kind':'existing_image','source_refs':[str(p)]},tmp_path/'assets',[p])
    assert verify_asset(a)


def test_operator_recovery_keeps_failed_evidence_and_completed_prefix(tmp_path):
    from partner.event_fabric.flows import EventFlowController,EventFlowStore,EventFlowDefinition,FlowNode
    d=EventFlowDefinition('test','1',(FlowNode('first','a.first'),FlowNode('second','a.second',('first',))))
    c=EventFlowController(EventFlowStore(tmp_path));s=c.start(d,catalog_version='v',task_id='j',project_id='p',instance_id='01')
    c.mark_terminal(s,d,'first',event_id='e1',summary={'status':'completed'})
    s.node_outputs['second']={'ok':False,'error':'actual failure'}
    c.mark_terminal(s,d,'second',event_id='e2',summary={'status':'failed'})
    c.retry_failed_node(s,d,'second',reason='implemented and tested fix',idempotent=True)
    assert s.completed_node_ids==['first'] and s.ready_node_ids==['second']
    assert s.recovery_history[0]['event_id']=='e2' and s.recovery_history[0]['output']['error']=='actual failure'


def test_short_code_excerpt_is_compact_and_keeps_real_line_range(tmp_path):
    from PIL import Image
    source=tmp_path/'example.py';source.write_text('def route(ctx):\n    return ctx.channel\n')
    asset=render({'id':'F01','kind':'code_excerpt','source_refs':[str(source)],'start_line':1,'end_line':2},tmp_path/'figures',[source])
    verify_asset(asset)
    with Image.open(asset['path']) as image:
        assert image.width/image.height>3
    assert asset['measured']=={'start_line':1,'end_line':2,'verbatim':True}


def test_jsonl_distribution_validates_and_renders_all_actual_rows(tmp_path):
    from partner.presentation.figure_plan import validate
    source=tmp_path/'scores.jsonl'
    source.write_text('\n'.join(json.dumps({'score':v}) for v in [1,2,7,9]))
    plans,errors=validate([{'id':'F01','kind':'distribution','source_refs':['E01'],'rows_key':'','value_key':'score','caption':'实际记录分布'}],[{'evidence_id':'E01','path':str(source),'exists':True}])
    assert not errors
    asset=render(plans[0],tmp_path/'plots',[source])
    assert asset['measured']['count']==4


def test_figure_catalog_exposes_real_array_paths_not_preview_wrappers(tmp_path):
    from partner.presentation.figure_plan import source_catalog
    p=tmp_path/'result.json';p.write_text(json.dumps({'results':[{'score':i,'name':str(i)} for i in range(20)]}))
    catalog=source_catalog([{'evidence_id':'E01','path':str(p),'exists':True}])
    array=catalog[0]['actual_arrays'][0]
    assert array['rows_key']=='results' and array['count']==20
    assert array['numeric_fields']==['score']


def test_status_answer_critic_sees_runtime_evidence_not_just_user_question(monkeypatch):
    from partner.events import presentation
    prompts=[]
    def model(ctx,*,purpose,prompt):
        prompts.append((purpose,prompt))
        return (json.dumps({'unsupported_claims':[]} if purpose=='message_factcheck' else {'accepted':True,'problems':[],'revised_message':''}),{})
    monkeypatch.setattr(presentation,'call_model',model)
    result=presentation.message_critic(SimpleNamespace(),{'request':'现在有什么进展','message':'实际结果已生成，后续核验未完成。','flow_outputs':{'answer':{'answer':'实际结果已生成，后续核验未完成。','semantic_output':{'runtime_status':{'source':'read_only_actual_runtime_receipts','jobs':[{'execution_summary':'measured test receipt marker'}]}}}}})
    assert result['ok']
    assert all('measured test receipt marker' in prompt for _,prompt in prompts)


def test_explicit_report_sources_do_not_pull_unrelated_historical_refs(tmp_path):
    from partner.events.presentation import report_sources_collect
    old=tmp_path/'old.json';old.write_text('{"obsolete":true}')
    current=tmp_path/'current.json';current.write_text(json.dumps({'source_snapshot':str(old),'actual':23}))
    result=report_sources_collect(None,{'intent_contract':{'evidence_refs':[str(current)],'expand_evidence_refs':False}})
    assert [r['path'] for r in result['semantic_output']['sources']]==[str(current)]


def test_distribution_validation_checks_heterogeneous_rows(tmp_path):
    from partner.presentation.figure_plan import validate
    import json
    p = tmp_path / 'mixed.json'
    p.write_text(json.dumps([{'ok': 1}, {'err': 'FileNotFoundError'}]))
    plan = {'id': 'F1', 'kind': 'distribution', 'source_refs': ['E1'], 'rows_key': '', 'value_key': 'ok'}
    normalized, errors = validate([plan], [{'evidence_id': 'E1', 'path': str(p), 'exists': True}])
    assert not normalized and 'row 1' in errors[0] and 'numeric' in errors[0]


def test_cycle_figure_options_are_executable_and_reject_json_image(tmp_path):
    import json
    from partner.presentation.figure_plan import executable_choices, validate
    p = tmp_path / 'data.json'; p.write_text(json.dumps({'rows': [{'value': 2}, {'value': 5}]}))
    code = tmp_path / 'run.py'; code.write_text('def measured():\n    return 2\n')
    sources = [{'evidence_id': 'E1', 'path': str(p), 'exists': True}, {'evidence_id': 'E2', 'path': str(code), 'exists': True}]
    choices = executable_choices(sources)
    # Two values do not constitute a useful distribution for a report.
    assert {r['plan']['kind'] for r in choices} == {'code_excerpt'}
    assert all(not validate([r['plan']], sources)[1] for r in choices)
    _, errors = validate([{'id': 'F1', 'kind': 'existing_image', 'source_refs': ['E1']}], sources)
    assert errors and 'real image file' in errors[0]
