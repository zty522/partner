import json
from pathlib import Path
from partner.index.stream_projection import StreamProjection
from partner.memory import EventMemory
from partner.event_fabric import EventLedger, EventSummary


def test_summary_is_fresh_exact_and_workspace_isolated(tmp_path):
    a=EventLedger(tmp_path/'a');b=EventLedger(tmp_path/'b')
    event=a.create('test.one','project',project_id='p')
    assert not a.has_summary(event.event_id)
    a.complete(event,EventSummary(event_id=event.event_id,status='completed',headline='yes',outcome='actual',evidence_refs=['proof']))
    assert a.has_summary(event.event_id)
    row=a.recent_summaries(limit=1,project_id='p')[0]
    assert row['outcome']=='actual' and row['evidence_refs']==['proof']
    assert not b.has_summary(event.event_id)


def test_stream_partial_line_and_failed_parse_preserve_watermark(tmp_path):
    p=tmp_path/'events.jsonl';p.write_text('{"event_id":"a"}\n{"event_id":')
    repo=StreamProjection(tmp_path)
    assert len(repo.rows(p))==1
    with p.open('a') as f:f.write('"b"}\n')
    assert len(repo.rows(p))==2
    with p.open('a') as f:f.write('broken\n')
    # Malformed source rows are skipped (never take the projection down);
    # the watermark keeps advancing, so a later valid row is still read.
    assert len(repo.rows(p))==2
    with p.open('a') as f:f.write('{"event_id":"c"}\n')
    assert len(repo.rows(p))==3


def test_memory_revoke_scope_and_consumption(tmp_path):
    m=EventMemory(tmp_path)
    m.append_semantic('habit',{'record_id':'h','status':'active','project_id':'p','content':'verify'})
    assert m.recall(project_id='p')['active_habits']
    assert not m.recall(project_id='other')['active_habits']
    m.append_semantic('habit',{'record_id':'h','status':'revoked','project_id':'p'})
    assert not m.recall(project_id='p')['active_habits']
    m.append_semantic('lesson',{'record_id':'l','content':'failure lesson','project_id':'p'})
    assert m.recall(project_id='p')['lessons'][0]['record_id']=='l'
    m.record_usage(event_id='e',flow_id='f',memory_ids=['l'],effect='used in plan')
    assert json.loads((m.directory/'usage.jsonl').read_text())['status']=='referenced'


def test_local_learning_flow_contains_real_reading_and_preserves_old_version():
    from partner.event_flows import build_flow_registry
    registry=build_flow_registry()
    flow=registry.get('learning_improvement_cycle')
    assert flow.version=='1.8.0'
    assert flow.node('local_compare').depends_on==('local_read',)
    assert flow.node('learning_evaluate').depends_on==('learning_commitment',)
    assert flow.node('render').event_type=='improvement.report'
    assert registry.get('learning_improvement_cycle',version='1.2.0').version=='1.2.0'


def test_resource_budget_limits_actual_read(tmp_path):
    from partner.index.resource_catalog import ResourceCatalog
    p=tmp_path/'large.md';p.write_text('x'*10000)
    repo=ResourceCatalog(tmp_path);repo.register(p,'document')
    result=repo.read(repo.query('document')[0]['path'],max_bytes=30)
    assert result['bytes_read']==31 and result['truncated']


def test_resource_maintenance_prunes_missing_legacy_paths(tmp_path):
    from partner.index.resource_catalog import ResourceCatalog
    root=tmp_path/'benchmark';root.mkdir()
    current=root/'test_current.py';current.write_text('def test_ok(): pass')
    legacy=tmp_path/'tests'/'test_old.py';legacy.parent.mkdir();legacy.write_text('old')
    repo=ResourceCatalog(tmp_path)
    repo.register(legacy,'code','benchmark')
    legacy.unlink()
    assert repo.maintain(root,'code',scope='benchmark')==1
    assert [Path(row['path']).name for row in repo.query('code',scope='benchmark')]==['test_current.py']


def test_unchanged_resource_registration_does_not_rewrite_index(tmp_path):
    from partner.index.resource_catalog import ResourceCatalog
    from partner.index.sqlite_base import get_connection
    path = tmp_path / 'source.md'; path.write_text('stable')
    repo = ResourceCatalog(tmp_path)
    repo.register(path, 'external', 'literature', {'source':'local'})
    connection = get_connection(repo.db)
    before = connection.total_changes
    repo.register(path, 'external', 'literature', {'source':'local'})
    assert connection.total_changes == before


def test_local_learning_reads_indexed_source_and_rejects_invented_quote(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from partner.events import local_learning
    from partner.index.resource_catalog import ResourceCatalog
    p=tmp_path/'external'/'notes.md';p.parent.mkdir();p.write_text('Use a durable outbox for delivery.')
    repo=ResourceCatalog(tmp_path);repo.register(p,'external')
    ctx=SimpleNamespace(workspace=str(tmp_path),working_dir=str(tmp_path),job_id='j',instance_id='02')
    monkeypatch.setattr(local_learning,'call_model',lambda *a,**k:(json.dumps({'paths':[str(p)],'question':'delivery'}),{}))
    out=local_learning.read_local(ctx,{})
    actual=json.loads(Path(out['semantic_output']['path']).read_text())
    assert actual['readings'][0]['text']==p.read_text()
    from partner.events import improvement
    monkeypatch.setattr(improvement,'saved_hop',lambda *a:out['semantic_output'])
    monkeypatch.setattr(local_learning,'call_model',lambda *a,**k:(json.dumps({'claims':[{'path':str(p),'quote':'invented'}]}),{}))
    import pytest
    with pytest.raises(ValueError,match='unknown source quote span'):local_learning.compare_local(ctx,{})


def test_local_learning_removes_seen_candidates_before_model_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from partner.events import local_learning
    from partner.index.resource_catalog import ResourceCatalog
    import hashlib

    external = tmp_path / 'external'; external.mkdir()
    seen = external / 'seen.md'; seen.write_text('already read')
    unseen = external / 'unseen.md'; unseen.write_text('new evidence')
    repo = ResourceCatalog(tmp_path)
    repo.register(seen, 'external'); repo.register(unseen, 'external')
    ledger = local_learning._reading_ledger(str(tmp_path)); ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({'source_sha256': hashlib.sha256(seen.read_bytes()).hexdigest(),
                                  'path': str(seen)}) + '\n')
    def select(*args, **kwargs):
        assert str(seen) not in kwargs['prompt']
        assert str(unseen) in kwargs['prompt']
        return json.dumps({'paths': [str(unseen)], 'question': 'novelty'}), {}
    monkeypatch.setattr(local_learning, 'call_model', select)
    ctx = SimpleNamespace(workspace=str(tmp_path), working_dir=str(tmp_path),
                          job_id='j2', instance_id='02')
    out = local_learning.read_local(ctx, {})
    assert out['semantic_output']['source_paths'] == [str(unseen)]
    assert out['semantic_output']['novel_source_count'] == 1


def test_local_learning_repairs_model_path_outside_index(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from partner.events import local_learning
    from partner.index.resource_catalog import ResourceCatalog

    external = tmp_path / 'external'; external.mkdir()
    eligible = external / 'eligible.md'; eligible.write_text('bounded evidence')
    ResourceCatalog(tmp_path).register(eligible, 'external')
    monkeypatch.setattr(local_learning, 'call_model', lambda *a, **k: (
        json.dumps({'paths': ['/hallucinated.md'], 'question': 'repair'}), {}))
    ctx = SimpleNamespace(workspace=str(tmp_path), working_dir=str(tmp_path),
                          job_id='j3', instance_id='02')
    out = local_learning.read_local(ctx, {})
    assert out['semantic_output']['source_paths'] == [str(eligible)]
    assert out['semantic_output']['selection_repaired'] is True
    artifact = json.loads(Path(out['semantic_output']['path']).read_text())
    assert artifact['invalid_paths'] == ['/hallucinated.md']


def test_recalled_memory_reaches_prompt_and_terminal_receipt(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from partner.events import project
    m=EventMemory(tmp_path)
    m.append_semantic('lesson',{'record_id':'lesson1','project_id':'p','content':'Check measured results'})
    ledger=EventLedger(tmp_path);event=ledger.create('project.plan_propose','project',project_id='p',flow_id='f')
    def llm(*args,**kwargs):
        assert 'Check measured results' in kwargs['prompt']
        return json.dumps({'reason':'verify measurements','memory_usage':[{'record_id':'lesson1','status':'applied','effect':'added check'}]}),{}
    monkeypatch.setattr(project,'call_model',llm)
    params={'flow_outputs':{'recall':{'semantic_output':m.recall(project_id='p')}},'event_id':event.event_id,'flow_id':'f'}
    project._deliberate(SimpleNamespace(workspace=str(tmp_path)),params,'plan','plan')
    ledger.complete(event,EventSummary(event_id=event.event_id,status='completed',headline='plan',outcome='done',evidence_refs=['plan.json']))
    row=json.loads((m.directory/'usage_outcomes.jsonl').read_text())
    assert row['memory_ids']==['lesson1'] and row['terminal_status']=='completed'
    assert not row['causal_improvement_verified']


def test_exact_flow_lookup_does_not_lose_older_scope(tmp_path):
    ledger=EventLedger(tmp_path)
    a=ledger.create('test','project',project_id='p',flow_id='wanted')
    b=ledger.create('test','project',project_id='q',flow_id='other')
    result=ledger._projection().flow_events(ledger.events_path,['wanted'])
    assert set(result)=={a.event_id} and b.event_id not in result
