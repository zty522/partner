import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace


def _ctx(root, job_id='job_effect'):
    work = root / 'work'
    work.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(workspace=str(root), working_dir=str(work),
                           job_id=job_id, instance_id='01', project_id='p')


def test_materialized_blueprint_controls_executed_nodes_and_hash(tmp_path):
    from partner.event_fabric.flows import EventFlowController, EventFlowStore
    from partner.event_flows import build_flow_registry

    definition = build_flow_registry().get('project_cycle_round')
    controller = EventFlowController(EventFlowStore(tmp_path))
    state = controller.start(definition, catalog_version='test', task_id='job',
                             project_id='p', instance_id='01')
    selected = [
        'project.plan_propose', 'core.state_build', 'core.commitment_freeze',
        'project.action_execute', 'project.outcome_verify',
        'project.outcome_reflect', 'core.settlement',
        'cycle.iteration_learning_effect', 'cycle.iteration_next_decide',
        'cycle.iteration_budget_guard',
    ]
    event_number = 0
    while state.ready_node_ids:
        node_id = state.ready_node_ids[0]
        event_number += 1
        semantic = {'event_sequence': selected} if node_id == 'design_critic' else {}
        state = controller.mark_terminal(
            state, definition, node_id, event_id=f'e{event_number}',
            summary={'status': 'completed', 'semantic_output': semantic})
    assert state.status == 'completed'
    assert {'recall', 'inspect'} <= set(state.skipped_node_ids)
    assert state.run_context['actual_event_sequence'] == [
        'cycle.input_resolve', 'cycle.input_eligibility', 'supervise.round_plan',
        'cycle.round_design', 'cycle.round_blueprint_critic', *selected]
    assert state.run_context['actual_flow_hash'] == state.run_context['planned_flow_hash']


def test_input_resolution_accepts_structured_explicit_refs(tmp_path):
    from partner.events.cycle import input_resolve

    source = tmp_path / 'input.json'
    source.write_text('{"x":1}', encoding='utf-8')
    out = input_resolve(_ctx(tmp_path), {
        'round_number': 1,
        'intent_contract': {'evidence_refs': [
            {'path': str(source)}, {'path': str(tmp_path / 'missing.json')}],
        },
    })['semantic_output']
    assert out['resolved_inputs'][0]['source'] == 'explicit'
    assert out['unresolved_explicit_refs'] == [str(tmp_path / 'missing.json')]


def test_learning_abstains_without_content_adapter(tmp_path, monkeypatch):
    from partner.events import improvement

    idea = {'title': 'unmapped domain idea', 'hypothesis': 'a novel biology claim',
            'minimal_experiment': 'wet lab assay', 'expected_effect': 'higher yield',
            'source_basis': ['/external/paper.md']}
    values = {'local_ideas': {'ideas': [idea]}}
    monkeypatch.setattr(improvement, 'saved_hop',
                        lambda _ctx, _params, name: values.get(name, {}))
    commitment = improvement.learning_commitment(_ctx(tmp_path), {})['semantic_output']
    values['learning_commitment'] = commitment
    comparison = improvement.learning_downstream_evaluate(
        _ctx(tmp_path), {})['semantic_output']
    values['learning_evaluate'] = comparison
    settlement = improvement.learning_settlement(_ctx(tmp_path), {})['semantic_output']
    assert commitment['executable'] is False
    assert comparison['status'] == 'invalid'
    assert comparison['effect'] is None
    assert settlement['decision'] == 'invalid'
    assert settlement['production_effective'] is False


def test_distinct_learning_mechanisms_use_distinct_evaluators(tmp_path, monkeypatch):
    from partner.events import improvement

    def execute(idea):
        values = {'local_ideas': {'ideas': [idea]}}
        monkeypatch.setattr(improvement, 'saved_hop',
                            lambda _ctx, _params, name: values.get(name, {}))
        commitment = improvement.learning_commitment(_ctx(tmp_path), {})['semantic_output']
        values['learning_commitment'] = commitment
        comparison = improvement.learning_downstream_evaluate(
            _ctx(tmp_path), {})['semantic_output']
        return commitment, comparison

    atomic, atomic_result = execute({
        'title': 'atomic rename', 'hypothesis': 'atomic writes avoid torn JSON',
        'minimal_experiment': 'interrupt writes', 'expected_effect': 'lower corruption',
        'source_basis': ['/external/a.md']})
    rrf, rrf_result = execute({
        'title': 'reciprocal rank fusion', 'hypothesis': 'RRF merges complementary retrieval',
        'minimal_experiment': 'compare top-3 ranking', 'expected_effect': 'higher recall',
        'source_basis': ['/external/b.md']})
    assert atomic['experiment_adapter'] != rrf['experiment_adapter']
    assert atomic_result['metric'] != rrf_result['metric']
    assert atomic_result['effect'] > 0
    assert rrf_result['effect'] > 0


def test_invalid_formal_benchmark_overrules_exploratory_success(tmp_path):
    from partner.events.cycle import final_state_freeze

    ctx = _ctx(tmp_path)
    root = tmp_path / 'state/cycles/job_effect'
    root.mkdir(parents=True)
    (root / 'assessment.json').write_text(json.dumps({
        'summary': '探索轮声称候选改善',
        'benchmark_result': {'valid': False, 'decision': None, 'effect': None},
        'failures': ['formal benchmark invalid']}), encoding='utf-8')
    (root / 'round_evidence_table.json').write_text(json.dumps({
        'rounds': [{'round_number': 1, 'verified': True, 'status': 'completed'}]}),
        encoding='utf-8')
    (root / 'benchmark_request.json').write_text('{"triggered":true}', encoding='utf-8')
    for name in ('learning_summary.json', 'partner_audit.json',
                 'evolution_gate.json', 'evolve.json'):
        (root / name).write_text('{}', encoding='utf-8')
    value = final_state_freeze(ctx, {'intent_contract': {'goal': 'test'}})['semantic_output']
    assert value['research_outcome']['status'] == 'inconclusive'
    assert value['research_outcome']['claim_conflict_resolved'] is True
    assert '不能' in value['research_outcome']['authoritative_conclusion']


def test_registry_retains_pinned_pre_upgrade_flows():
    from partner.event_flows import build_flow_registry

    registry = build_flow_registry()
    assert registry.get('project_cycle_round', version='3.0.0').node('design')
    assert registry.get('project_cycle', version='3.0.0').node('seal')
    assert registry.get('autonomous_evolution', version='3.0.0').node('tests').depends_on == ('design_confirm',)
    assert registry.get('meta_cycle', version='2.0.0').node('coordinate').event_type == 'meta.coordinate'


def test_self_evolution_target_gate_links_test_to_patch_target(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution
    from partner.runtime import evolution_experiment

    repo = tmp_path / 'repo'
    (repo / 'partner/runtime').mkdir(parents=True)
    (repo / 'partner/events').mkdir(parents=True)
    (repo / 'partner/runtime/failure.py').write_text(
        'def normalize_failure_signature(value):\n    return value.lower()\n', encoding='utf-8')
    (repo / 'partner/events/failure_consumer.py').write_text(
        'from partner.runtime.failure import normalize_failure_signature\n'
        'def consume(value): return normalize_failure_signature(value)\n',
        encoding='utf-8')
    monkeypatch.setattr(evolution_experiment, 'REPO', repo)
    ctx = _ctx(tmp_path, 'job_gate')
    evolution = tmp_path / 'state/cycles/job_gate/evolution'
    evolution.mkdir(parents=True)
    (evolution / 'design_confirm.json').write_text(json.dumps({
        'issue': {'symptom': 'normalize_failure_signature returns unstable values'},
        'target_files': ['partner/runtime/failure.py'],
        'verification_files': ['partner/events/failure_consumer.py'],
    }), encoding='utf-8')
    (evolution / 'counter.json').write_text('{}', encoding='utf-8')
    (evolution / 'target_source_probe.json').write_text('{}', encoding='utf-8')
    result = autonomous_evolution.target_consistency(ctx, {'node_id': 'target_consistency'})
    assert result['ok'] is True
    assert result['semantic_output']['verification_links'] == [{
        'verification_file': 'partner/events/failure_consumer.py',
        'target_file': 'partner/runtime/failure.py'}]


def test_self_evolution_no_change_keeps_behavioral_verification_path(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution
    from partner.runtime import evolution_experiment

    repo = tmp_path / 'repo'
    (repo / 'partner/runtime').mkdir(parents=True)
    (repo / 'partner/runtime/current.py').write_text(
        'def current_behavior():\n    return "safe"\n', encoding='utf-8')
    monkeypatch.setattr(evolution_experiment, 'REPO', repo)
    ctx = _ctx(tmp_path, 'job_no_change')
    evolution = tmp_path / 'state/cycles/job_no_change/evolution'
    evolution.mkdir(parents=True)
    (evolution / 'design_confirm.json').write_text(json.dumps({
        'no_change': True,
        'issue': {'symptom': 'current_behavior may already be safe'},
        'target_files': [],
        'verification_files': ['partner/runtime/current.py'],
        'expectations': [{'kind': 'non_regression', 'test_name': 'test_current_behavior'}],
    }), encoding='utf-8')
    (evolution / 'counter.json').write_text('{}', encoding='utf-8')
    (evolution / 'target_source_probe.json').write_text('{}', encoding='utf-8')
    result = autonomous_evolution.target_consistency(ctx, {'node_id': 'target_consistency'})
    assert result['ok'] is True
    assert result['semantic_output']['no_change'] is True


def test_self_evolution_engineering_timeout_issue_waives_symbol_relevance(tmp_path, monkeypatch):
    """v8（断点C）：工程/运行时类问题（超时、拥堵等）不绑定源码符号，
    target 存在且可读即通过符号一致性门，避免真实修复被误拦
    （r7 job_75bec4c5 的 repeated-project-action-failure-2 即因 round_design 超时被拒）。"""
    from partner.events import autonomous_evolution
    from partner.runtime import evolution_experiment

    repo = tmp_path / 'repo'
    (repo / 'partner/runtime').mkdir(parents=True)
    (repo / 'partner/runtime/config.py').write_text(
        'TIME_BUDGET = 300\n', encoding='utf-8')
    monkeypatch.setattr(evolution_experiment, 'REPO', repo)
    ctx = _ctx(tmp_path, 'job_eng_timeout')
    evolution = tmp_path / 'state/cycles/job_eng_timeout/evolution'
    evolution.mkdir(parents=True)
    (evolution / 'design_confirm.json').write_text(json.dumps({
        'issue': {'symptom': 'round_design 事件表现为超过 300s 有效超时，qwen 拥堵导致每轮设计无法完成',
                  'hypothesis': '并发请求超过队列预算'},
        'target_files': ['partner/runtime/config.py'],
        'verification_files': [],
    }), encoding='utf-8')
    (evolution / 'counter.json').write_text('{}', encoding='utf-8')
    (evolution / 'target_source_probe.json').write_text('{}', encoding='utf-8')
    result = autonomous_evolution.target_consistency(ctx, {'node_id': 'target_consistency'})
    assert result['ok'] is True
    sem = result['semantic_output']
    assert sem['engineering_class'] is True
    assert sem['accepted'] is True



    runner = Path(__file__).parents[1] / 'studies/event_runtime/davis_target_feature_arm.py'
    dataset = Path('~/partner_workspace/benchmark_data/davis_pairs.csv')
    if not dataset.is_file():
        return
    output = tmp_path / 'validation.json'
    env = dict(__import__('os').environ,
               PARTNER_BENCHMARK_TASK_ID='three_hour_v4_02_target_kmer32',
               PARTNER_DECLARED_FEATURE='target_kmer32')
    completed = subprocess.run([
        sys.executable, str(runner), '--arm', 'candidate', '--dataset', str(dataset),
        '--output', str(output), '--validate-only'], env=env,
        capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    result = json.loads(output.read_text(encoding='utf-8'))
    assert result['valid'] is True
    assert result['declared_feature'] == 'target_kmer32'
    assert result['task_id'] == 'three_hour_v4_02_target_kmer32'


def test_meta_finalize_preserves_substantive_child_outcomes(tmp_path):
    from partner.events.meta_cycle import finalize
    from partner.events.presentation import message_compose

    ctx = _ctx(tmp_path, 'job_meta')
    root = tmp_path / 'state/cycles/job_meta'
    (root / 'meta').mkdir(parents=True)
    project_record = root / 'meta/project.json'
    project_record.write_text(json.dumps({
        'status': 'completed', 'flow_type': 'project_research_cycle', 'files': [],
        'node_outputs': {'final_state': {'semantic_output': {
            'research_outcome': {'status': 'validated_improvement',
                                 'authoritative_conclusion': 'candidate improved'}}}},
    }), encoding='utf-8')
    learning_record = root / 'meta/learning.json'
    learning_record.write_text(json.dumps({
        'status': 'completed', 'flow_type': 'learning_improvement_cycle', 'files': [],
        'node_outputs': {'narrative': {'semantic_output': {
            'active_learning': {'status': 'improved', 'run_count': 2}}}},
    }), encoding='utf-8')
    (root / 'meta_state.json').write_text(json.dumps({
        'history': [
            {'track': 'project', 'status': 'completed', 'record_path': str(project_record)},
            {'track': 'learning', 'status': 'completed', 'record_path': str(learning_record)},
        ]}), encoding='utf-8')
    result = finalize(ctx, {})
    final_state = json.loads((root / 'final_run_state.json').read_text(encoding='utf-8'))
    assert final_state['research_outcome']['status'] == 'validated_improvement'
    assert final_state['learning_outcome']['status'] == 'improved'
    message = message_compose(ctx, {'node_id': 'compose',
        'flow_outputs': {'finalize': result}})
    assert message['ok'] is True
    # _userify 会把机器词"结算/判定"替换为用户化的"确定"（用户可读性改造），
    # 因此里程碑消息以"最终确定："开头而非旧字面量"最终结算："。
    assert message['message'].startswith('最终确定：')
