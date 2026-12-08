from pathlib import Path
from types import SimpleNamespace
import json

from partner.events.improvement import (
    improvement_opportunity_assess,
    learning_commitment,
    learning_downstream_evaluate,
)
from partner.events.cycle import iteration_budget_guard
from partner.event_flows import build_flow_registry


def ctx(tmp_path):
    work = tmp_path / 'state/event_runtime/work/job_test'
    work.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(workspace=str(tmp_path), working_dir=str(work),
                           job_id='job_test', instance_id='05')


def sem(value):
    return value.get('semantic_output') or {}


def test_healthy_probe_does_not_manufacture_self_evolution_candidate(tmp_path):
    result = improvement_opportunity_assess(ctx(tmp_path), {'flow_outputs': {
        'observe_execute': {'semantic_output': {
            'observed_job_ids': ['job_ok'],
            'probed_paths': ['/tmp/job_ok.json'],
            'job_facts': [{'job_id': 'job_ok', 'anomalies': []}],
        }},
        'evidence_seal': {'semantic_output': {'bundle_id': 'bundle_ok'}},
    }})
    assert result['ok'] is True
    assert sem(result)['opportunities'] == []
    assert sem(result)['no_reproduced_defect'] is True


def test_text_to_experiment_learning_has_a_real_matched_adapter(tmp_path):
    idea = {
        'title': '文本到实验方案 JSON schema',
        'hypothesis': '结构化实验方案减少不可执行候选',
        'minimal_experiment': '相同 cases 比较自由文本与 schema validation',
        'expected_effect': '分类准确率上升',
        'failure_condition': '准确率不提高',
        'source_basis': ['/tmp/source.md'],
    }
    flow_outputs = {'local_ideas': {'semantic_output': {'ideas': [idea]}}}
    commitment = learning_commitment(ctx(tmp_path), {'flow_outputs': flow_outputs})
    frozen = sem(commitment)
    assert frozen['experiment_adapter'] == 'experiment_plan_schema_validation'
    assert frozen['executable'] is True
    evaluated = learning_downstream_evaluate(ctx(tmp_path), {'flow_outputs': {
        **flow_outputs, 'learning_commitment': commitment,
    }})
    value = sem(evaluated)
    assert value['status'] == 'completed'
    assert value['effect'] > 0
    assert value['learning_consumed'] is True


def test_objective_complete_is_rejected_without_criterion_evidence(tmp_path):
    cycle = tmp_path / 'state/cycles/job_test'
    cycle.mkdir(parents=True)
    (cycle / 'cycle_policy.json').write_text(json.dumps({
        'max_rounds': 3, 'minimum_rounds': 1,
        'continuation_mode': 'bounded_rounds',
    }), encoding='utf-8')
    result = iteration_budget_guard(ctx(tmp_path), {
        'round_number': 1,
        'intent_contract': {'success_criteria': ['产生窗口敏感性数值和图']},
        'flow_outputs': {
            'next_decide': {'semantic_output': {
                'route': 'complete', 'objective_complete': True,
                'success_criteria_assessment': [{
                    'criterion': '产生窗口敏感性数值和图',
                    'status': 'met', 'evidence_refs': ['/tmp/unverified.json'],
                }],
                'information_gain': '有数据可用性清单',
            }},
            'verify': {'semantic_output': {'evidence': []}},
        },
    })
    value = sem(result)
    assert value['objective_complete'] is False
    assert value['route'] == 'continue_project'
    assert 'original_success_criteria_not_evidence_complete' in value['guard_reasons']


def test_current_cycle_runs_required_benchmark_before_research_iteration():
    registry = build_flow_registry()
    cycle = registry.get('project_cycle')
    project = registry.get('project_research_cycle')
    assert cycle.version == '3.5.0'
    assert project.version == '1.5.0'
    assert cycle.node('benchmark').depends_on == ('corpus_eligibility',)
    assert cycle.node('iterate').depends_on == ('benchmark_settle',)
    # Recovery registry must retain the exact prior graphs.
    assert registry.get('project_cycle', version='3.2.0').node('benchmark').depends_on == ('iterate',)
    assert registry.get('project_research_cycle', version='1.1.0').node('benchmark').depends_on == ('iterate',)


def test_improvement_pdf_embeds_the_same_flow_graph(tmp_path):
    from partner.events.improvement import improvement_report
    flow_id = 'flow_test'
    flow_dir = tmp_path / 'state/event_flows'
    flow_dir.mkdir(parents=True)
    (flow_dir / f'{flow_id}.json').write_text(json.dumps({
        'flow_id': flow_id, 'flow_type': 'self_improvement_cycle',
        'status': 'running', 'completed_node_ids': ['observe_execute'],
        'failed_node_ids': [], 'node_event_ids': {'observe_execute': 'event_1'},
        'current_event_id': 'render',
    }), encoding='utf-8')
    context = ctx(tmp_path)
    result = improvement_report(context, {
        'flow_id': flow_id,
        'flow_outputs': {
            'observe_execute': {'semantic_output': {'observed_job_ids': ['job_source'], 'job_facts': []}},
            'opportunity_select': {'semantic_output': {'selected': []}},
            'outcome_settle': {'semantic_output': {'settled': False, 'production_effective': False}},
        },
    })
    assert result['ok'] is True
    pdf = Path(result['pdf_path'])
    assert pdf.is_file()
    assert (Path(context.working_dir) / 'flow_graph.png').is_file()
    import fitz
    with fitz.open(pdf) as document:
        assert sum(len(page.get_image_info()) for page in document) >= 1


def test_self_improvement_detects_and_targets_repeated_empty_evolution(tmp_path):
    from partner.events.improvement import (
        improvement_observe_execute, improvement_opportunity_select,
        improvement_experiment_request,
    )
    context = ctx(tmp_path)
    job_id = 'job_observed'
    log_dir = tmp_path / 'state/run_logs' / job_id
    log_dir.mkdir(parents=True)
    rows = [
        {'kind': 'flow_plan', 'flow_type': 'autonomous_evolution', 'flow_id': f'f{i}'}
        for i in range(3)
    ]
    (log_dir / 'events.jsonl').write_text(
        ''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    jobs = tmp_path / 'state/application/jobs'; jobs.mkdir(parents=True)
    (jobs / f'{job_id}.json').write_text(json.dumps({
        'job_id': job_id, 'status': 'completed', 'flow_type': 'self_improvement_cycle',
        'created_at': '2026-10-04T00:00:00+00:00',
        'started_at': '2026-10-04T00:00:01+00:00',
        'finished_at': '2026-10-04T00:05:00+00:00',
        'updated_at': '2026-10-04T00:05:00+00:00', 'report_policy': 'none',
    }), encoding='utf-8')
    observed = improvement_observe_execute(context, {'flow_outputs': {
        'observe_plan': {'semantic_output': {
            'available_evidence': [str(log_dir / 'events.jsonl')],
            'max_observation_steps': 1, 'observed_job_ids': [job_id],
        }},
    }})
    facts = sem(observed)['job_facts']
    assert 'repeated_autonomous_evolution_without_distinct_verified_defect' in facts[0]['anomalies']
    assessed = improvement_opportunity_assess(context, {'flow_outputs': {
        'observe_execute': observed,
        'evidence_seal': {'semantic_output': {'bundle_id': 'bundle_test', 'source_version': 'v1'}},
    }})
    assert len(sem(assessed)['opportunities']) == 1
    selected = improvement_opportunity_select(context, {'flow_outputs': {
        'opportunity_assess': assessed,
    }})
    request = improvement_experiment_request(context, {
        'node_id': 'experiment_request',
        'intent_contract': {'execution_constraints': {'evolution_cycle': True}},
        'flow_outputs': {'opportunity_select': selected, 'observe_execute': observed},
    })
    issue = sem(request)['cycle_child']['context']['experiment_context']['issue']
    assert issue['id'] == 'repeated_autonomous_evolution_without_distinct_verified_defect'
    assert issue['partner_target_files'] == ['partner/events/improvement.py']
