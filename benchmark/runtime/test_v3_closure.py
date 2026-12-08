import json
from pathlib import Path
from types import SimpleNamespace


def _ctx(tmp_path, job_id='job_test'):
    work = tmp_path / 'work'; work.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(workspace=str(tmp_path), working_dir=str(work),
                           job_id=job_id, instance_id='03', project_id='partner')


def test_optional_job_timestamps_stay_null_until_runtime(tmp_path):
    from partner.index.job_repository import JobRepository
    repo = JobRepository(tmp_path / 'jobs.db')
    repo.upsert_from_record({'job_id':'j','project_id':'p','status':'queued',
                             'created_at':'2026-01-01T00:00:00+00:00',
                             'updated_at':'2026-01-01T00:00:00+00:00'})
    row = repo.get_record('j')
    assert row['started_at'] is None
    assert row['finished_at'] is None


def test_terminal_upsert_uses_real_terminal_update_time(tmp_path):
    import time
    from partner.index.job_repository import JobRepository
    repo = JobRepository(tmp_path / 'jobs.db')
    base = {'job_id':'j','project_id':'p','status':'queued',
            'created_at':'2026-01-01T00:00:00+00:00',
            'updated_at':'2026-01-01T00:00:00+00:00'}
    repo.upsert_from_record(base)
    now = time.time()
    claimed = repo.claim_job('j', owner='worker', now=now, statuses=('queued',))
    record = {**base, 'status':'completed',
              'started_at':claimed['started_at'],
              'updated_at':now + 60}
    repo.upsert_from_record(record, owner='worker', fencing_token=claimed['fencing_token'])
    row = repo.get_record('j')
    assert abs(__import__('datetime').datetime.fromisoformat(row['started_at']).timestamp() - claimed['started_at']) < 0.01
    assert abs(__import__('datetime').datetime.fromisoformat(row['finished_at']).timestamp() - (now + 60)) < 0.01


def test_terminal_upsert_repairs_legacy_fabricated_finish_time(tmp_path):
    import sqlite3
    import time
    from partner.index.job_repository import JobRepository
    repo = JobRepository(tmp_path / 'jobs.db')
    base = {'job_id':'legacy','project_id':'p','status':'queued',
            'created_at':'2026-01-01T00:00:00+00:00',
            'updated_at':'2026-01-01T00:00:00+00:00'}
    repo.upsert_from_record(base)
    stale = time.time()
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('UPDATE jobs SET started_at=?, finished_at=? WHERE job_id=?',
                     (stale, stale, 'legacy'))
    claimed = repo.claim_job('legacy', owner='worker', now=stale, statuses=('queued',))
    terminal = stale + 90
    repo.upsert_from_record({**base, 'status':'completed',
                             'started_at':claimed['started_at'],
                             'finished_at':stale, 'updated_at':terminal},
                            owner='worker', fencing_token=claimed['fencing_token'])
    row = repo.get_record('legacy')
    actual = __import__('datetime').datetime.fromisoformat(row['finished_at']).timestamp()
    assert abs(actual - terminal) < 0.01


def test_expired_running_lease_can_be_reclaimed_after_worker_crash(tmp_path):
    from partner.index.job_repository import JobRepository
    repo = JobRepository(tmp_path / 'jobs.db')
    repo.upsert_from_record({'job_id':'recover','project_id':'p','status':'queued',
                             'created_at':'2026-01-01T00:00:00+00:00',
                             'updated_at':'2026-01-01T00:00:00+00:00'})
    first = repo.claim_job('recover', owner='dead-worker', now=1000,
                           statuses=('queued','running'))
    assert first and first['status'] == 'running'
    assert repo.claim_job('recover', owner='early-worker', now=1050) is None
    recovered = repo.claim_job('recover', owner='replacement-worker', now=1061)
    assert recovered and recovered['lease_owner'] == 'replacement-worker'
    assert recovered['fencing_token'] == first['fencing_token'] + 1


def test_explicit_observation_boundary_never_falls_back(tmp_path):
    from partner.events.improvement import improvement_observe_plan
    ctx = _ctx(tmp_path)
    out = improvement_observe_plan(ctx, {'intent_contract': {'execution_constraints': {
        'observation_job_ids':['job_missing']}}})['semantic_output']
    assert out['blocked'] is True
    assert out['available_evidence'] == []
    assert out['evidence_boundary'] == 'explicit_jobs_only'


def test_observation_emits_structured_job_time_anomaly(tmp_path):
    from partner.events import improvement
    ctx = _ctx(tmp_path, 'job_audit')
    log = tmp_path/'state/run_logs/job_old/events.jsonl'; log.parent.mkdir(parents=True)
    log.write_text('{"status":"completed"}\n')
    job = tmp_path/'state/application/jobs/job_old.json'; job.parent.mkdir(parents=True)
    job.write_text(json.dumps({'status':'completed','flow_type':'project_cycle',
        'started_at':'2026-01-01T00:00:01+00:00','finished_at':'2026-01-01T00:00:01+00:00',
        'updated_at':'2026-01-01T00:03:00+00:00'}))
    old = improvement.saved_hop
    improvement.saved_hop = lambda *_a, **_k: {
        'available_evidence':[str(log)], 'max_observation_steps':2,
        'requested_job_ids':['job_old'], 'observed_job_ids':['job_old'],
        'evidence_boundary':'explicit_jobs_only'}
    try:
        out = improvement.improvement_observe_execute(ctx,{})['semantic_output']
    finally:
        improvement.saved_hop = old
    assert out['job_facts'][0]['anomalies'] == [
        'finished_at_precedes_last_update', 'zero_duration_terminal_job']
    assert Path(out['observation_record']).is_file()


def test_learning_downstream_comparison_is_matched_and_bounded(tmp_path, monkeypatch):
    from partner.events import improvement
    ctx = _ctx(tmp_path, 'job_learning')
    idea = {'title':'atomic state write','hypothesis':'atomic rename prevents torn JSON','minimal_experiment':'interrupt atomic writes',
            'expected_effect':'lower corruption rate','failure_condition':'no improvement',
            'source_evidence':[{'source_sha256':'abc','quote_spans':[{'quote_id':'q1','quote':'evidence'}]}]}
    values = {'local_ideas':{'ideas':[idea]}}
    monkeypatch.setattr(improvement,'saved_hop',lambda _c,_p,name: values.get(name,{}))
    commitment = improvement.learning_commitment(ctx,{})['semantic_output']
    values['learning_commitment'] = commitment
    comparison = improvement.learning_downstream_evaluate(ctx,{})['semantic_output']
    values['learning_evaluate'] = comparison
    settlement = improvement.learning_settlement(ctx,{})['semantic_output']
    assert comparison['metric'] == 'state_corruption_rate'
    assert comparison['baseline'] == 1.0
    assert comparison['candidate'] == 0.0
    assert comparison['learning_consumed'] is True
    assert settlement['decision'] == 'improved'
    assert settlement['production_effective'] is False


def test_improvement_finish_uses_actual_flow_type(tmp_path):
    from partner.events.improvement import improvement_finish
    ctx = _ctx(tmp_path)
    flows = tmp_path/'state/event_flows'; flows.mkdir(parents=True)
    (flows/'flow_l.json').write_text(json.dumps({'flow_type':'learning_improvement_cycle'}))
    out = improvement_finish(ctx, {'flow_id':'flow_l'})['semantic_output']
    assert out['mode'] == 'learning_improvement'


def test_runtime_verify_module_name_does_not_truncate_repository():
    from partner.runtime.evolution_experiment import _module_name
    assert _module_name('partner/index/job_repository.py') == 'partner.index.job_repository'
    assert _module_name('partner/index/__init__.py') == 'partner.index'
