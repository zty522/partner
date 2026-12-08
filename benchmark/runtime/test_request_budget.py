import pytest
from partner.runtime.request_budget import validate_constraints, expired, round_limit


def test_deadline_boundary_and_default_compatibility():
    assert not expired({}, now=100)
    contract={'execution_constraints':validate_constraints({'run_until_epoch':100,'max_rounds':50})}
    assert not expired(contract, now=99)
    assert expired(contract, now=100)
    assert round_limit(contract,12)==50
    assert round_limit({},12)==12


def test_duration_driven_contract_is_validated_without_round_cap():
    value = validate_constraints({
        'continuation_mode': 'until_deadline',
        'run_duration_seconds': 10800,
        'finalization_reserve_seconds': 600,
    })
    assert value['run_duration_seconds'] == 10800
    assert 'max_rounds' not in value


@pytest.mark.parametrize('value',[{'run_until_epoch':float('nan')},{'max_rounds':51},
                                  {'run_duration_seconds':60},
                                  {'continuation_mode':'until_deadline'},
                                  {'unbounded':True}])
def test_invalid_budgets_rejected(value):
    with pytest.raises(ValueError):validate_constraints(value)


def test_proposal_only_blocks_execution_and_promotion():
    from partner.events.self_evolution import candidate_isolate,promotion_decide
    params={'intent_contract':{'execution_constraints':{'proposal_only':True}}}
    assert candidate_isolate(None,params)['status']=='blocked'
    assert promotion_decide(None,params)['status']=='blocked'


@pytest.mark.parametrize('deadline,expected',[(1,0),(9999999999,1)])
def test_continuation_obeys_deadline_and_inherits_restrictions(tmp_path,deadline,expected):
    from partner.runtime.event_worker import EventWorker
    from partner.application.models import JobRecord
    worker=EventWorker(tmp_path,'03',shared_mode=True)
    flow=worker.controller.start(worker.flows.get('new_project'),catalog_version=worker.catalog.version,
        task_id='root',project_id='review',instance_id='03')
    flow.selected_route='continue_project';worker.store.save(flow)
    constraints={'run_until_epoch':deadline,'max_rounds':50,'proposal_only':True}
    job=JobRecord(job_id='root',status='completed',flow_id=flow.flow_id,flow_type='new_project',
        project_id='review',root_event_id='request',request='read sources and refine proposal',
        origin_instance='03',assigned_instance='03',report_policy='none',intent_contract={'execution_constraints':constraints})
    from partner.index.job_repository import init
    init(tmp_path).upsert_from_record(job.to_dict())
    worker._maybe_continue_iteration(job)
    children=[worker._load_job(p) for p in worker.jobs_dir.glob('*.json') if p.stem!='root']
    assert len(children)==expected
    if children:assert children[0].intent_contract['execution_constraints']==constraints
