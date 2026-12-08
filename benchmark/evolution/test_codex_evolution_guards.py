import json
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from partner.runtime.test_validity import classify_preflight
from partner.events import autonomous_evolution as evo


def test_mock_target_error_is_not_reproduction(tmp_path):
    p = tmp_path/'junit.xml'
    p.write_text('<testsuite><testcase name="test_x"><failure message="AttributeError: missing mock target"/></testcase></testsuite>')
    result = classify_preflight({'executed':True,'exit_code':1,'junit_path':str(p)}, {'reproducer_names':['test_x']})
    assert not result['valid']
    assert result['classification'] == 'test_invalid'


def test_nonregression_must_pass_before_change(tmp_path):
    p=tmp_path/'junit.xml'
    p.write_text('<testsuite><testcase name="test_x"><failure message="AssertionError"/></testcase></testsuite>')
    result=classify_preflight({'executed':True,'exit_code':1,'junit_path':str(p)}, {'reproducer_names':['test_x'], 'expectations':[{'test_name':'test_x','kind':'non_regression'}]})
    assert result['classification']=='baseline_contract_unmet'


def test_declared_repair_pytest_fail_is_a_target_failure(tmp_path):
    p = tmp_path / 'junit.xml'
    p.write_text('<testsuite><testcase name="test_x"><failure message="Failed: old behavior reproduced"/></testcase></testsuite>')
    result = classify_preflight(
        {'executed': True, 'exit_code': 1, 'junit_path': str(p)},
        {'reproducer_names': ['test_x'],
         'expectations': [{'test_name': 'test_x', 'kind': 'repair'}]})
    assert result['valid']
    assert result['kind_classifications'] == [{'test': 'test_x', 'kind': 'target_failure'}]


def test_counter_cannot_choose_refuted_issue(tmp_path, monkeypatch):
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='job')
    monkeypatch.setattr(evo,'cycle_view',lambda x:{})
    monkeypatch.setattr(evo,'source_view',lambda x:{})
    monkeypatch.setattr(evo,'ask',lambda *a,**kw:{'semantic_output':{'issues_review':[{'id':'x','verdict':'refuted'}],'selected_issue':{'id':'x'}}})
    out=evo.counter(ctx,{'node_id':'counter'})
    assert not out['semantic_output']['selected_issue']


def test_freeze_rejects_stale_review(tmp_path):
    ctx=SimpleNamespace(workspace=str(tmp_path),job_id='job')
    d=evo.directory(ctx);d.mkdir(parents=True)
    (d/'tests.json').write_text(json.dumps({'test_code':'new version'}))
    (d/'tests_review.json').write_text(json.dumps({'accepted':True,'plan_sha256':'old'}))
    assert not evo.freeze(ctx,{'node_id':'freeze'})['semantic_output']['ready']


def test_fenced_checkpoint_rejects_other_owner(tmp_path):
    from partner.index.job_repository import JobRepository
    repo=JobRepository(tmp_path/'jobs.db')
    repo.upsert_from_record({'job_id':'j','status':'queued'})
    claim=repo.claim_job('j',owner='a',instance_id='01')
    import pytest
    with pytest.raises(RuntimeError,match='ownership'):
        repo.upsert_from_record({'job_id':'j','status':'completed'},owner='b',fencing_token=claim['fencing_token'])
    assert repo.get_record('j')['status']=='running'
    repo.upsert_from_record({'job_id':'j','status':'completed'},owner='a',fencing_token=claim['fencing_token'],projection_path=tmp_path/'j.json')
    assert repo.get_record('j')['status']=='completed'
    assert repo.outbox_pending()
