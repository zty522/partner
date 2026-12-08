from partner.event_flows import build_flow_registry
from partner.events.cycle import _action_signature
from partner.runtime.lifecycle_notifications import should_publish
from partner.events.delivery import send_text, _outbound_name
from partner.events.improvement import improvement_iteration_controller
from types import SimpleNamespace
import json


def test_semantic_action_signature_ignores_wording_only_fields():
    one = {'round_goal': 'train candidate', 'intervention': 'add target feature',
           'measurement': 'RMSE', 'executor': 'project.agent_action'}
    two = {**one, 'why_new': 'different prose', 'hypothesis': 'rewritten claim'}
    assert _action_signature(one) == _action_signature(two)


def test_explicit_top_level_workstream_flows_are_registered():
    names = set(build_flow_registry().names())
    assert {'project_research_cycle', 'learning_improvement_cycle',
            'self_improvement_cycle', 'learning_improvement_round',
            'self_improvement_round', 'meta_cycle'} <= names


def test_improvement_flows_wait_for_text_and_pdf_channel_ack():
    registry = build_flow_registry()
    for name in ('learning_improvement_cycle', 'self_improvement_cycle'):
        flow = registry.get(name)
        by_id = {node.node_id: node for node in flow.nodes}
        assert by_id['improvement_message_ack'].event_type == 'cycle.delivery_settle'
        assert by_id['render'].depends_on == ('improvement_message_ack',)
        assert by_id['improvement_report_ack'].event_type == 'cycle.delivery_settle'
        assert by_id['finish'].depends_on == ('promote',)


def test_long_learning_flow_repeats_evidence_rounds_without_repeating_delivery(tmp_path):
    registry = build_flow_registry()
    root = registry.get('learning_improvement_cycle')
    child = registry.get('learning_improvement_round')
    assert root.node('narrative').depends_on == ('iterate_more',)
    assert not {'send_message', 'send_report', 'render'} & {node.node_id for node in child.nodes}
    assert child.version == '1.1.0'
    assert {'local_read', 'local_compare', 'local_ideas', 'learning_commitment',
            'learning_evaluate', 'learning_settlement'} <= {
                node.node_id for node in child.nodes}
    job_id = 'job_long'
    job_dir = tmp_path / 'state/application/jobs'; job_dir.mkdir(parents=True)
    (job_dir / f'{job_id}.json').write_text(json.dumps({
        'created_at': '2026-10-04T00:00:00+00:00'}))
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id=job_id)
    result = improvement_iteration_controller(ctx, {
        'node_id': 'iterate_more', 'request': 'learn',
        'intent_contract': {'mode': 'learning_improvement', 'execution_constraints': {
            'continuation_mode': 'until_deadline', 'run_duration_seconds': 10**9,
            'finalization_reserve_seconds': 60}},
        'flow_outputs': {'local_read': {'semantic_output': {
            'source_paths': ['/external/a.md'], 'novel_source_count': 1}},
            'learning_settlement': {'semantic_output': {'decision': 'confirmed', 'effect': .2}}},
    })
    assert result['cycle_child']['flow'] == 'learning_improvement_round'
    assert result['cycle_child']['repeat_owner'] is True


def test_factual_improvement_narrative_is_an_accepted_reviewed_message(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id='job_x',
                          project_id='partner', instance_id='05', channel='local')
    narrative = {'ok': True, 'message': '发现真实缺陷并完成隔离比较。',
                 'semantic_output': {'headline': '发现真实缺陷并完成隔离比较。'}}
    result = send_text(ctx, {
        'previous': narrative, 'flow_outputs': {'narrative': narrative},
        'intent_contract': {'execution_constraints': {'evolution_cycle': True}},
    })
    assert result['ok']
    assert result['message'] == '发现真实缺陷并完成隔离比较。'


def test_each_flow_delivery_event_has_an_independent_receipt_name():
    ctx = SimpleNamespace(job_id='job_x')
    one = _outbound_name(ctx, {'flow_id': 'flow_x', 'node_id': 'send_message'})
    two = _outbound_name(ctx, {'flow_id': 'flow_x', 'node_id': 'send_report'})
    assert one != two
    assert one.endswith('.send_message.json')


def test_standard_notifications_keep_event_noise_out_of_user_channel():
    assert not should_publish(mode='standard', lifecycle_phase='event_started', node_id='execute')
    assert should_publish(mode='standard', lifecycle_phase='event_failed', node_id='execute')
    assert not should_publish(mode='standard', lifecycle_phase='flow_completed',
                              is_child_flow=True, flow_name='learning_improvement_round')
