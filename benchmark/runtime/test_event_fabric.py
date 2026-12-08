import json

import pytest

from partner.event_fabric import EventCatalog, EventDefinition, EventLedger, EventSummary, NextEventSelector
from partner.event_fabric.models import EventEnvelope
from partner.event_fabric.projector import project_summary


def test_terminal_event_requires_structured_summary(tmp_path):
    ledger = EventLedger(tmp_path)
    event = ledger.create("project.round", "project", project_id="molecular_generation")
    with pytest.raises(ValueError):
        ledger.complete(event, EventSummary(event_id=event.event_id, status="running", headline="x"))
    with pytest.raises(ValueError):
        ledger.complete(event, EventSummary(event_id=event.event_id, status="completed", headline=""))


def test_ledger_is_append_only_hash_linked_and_queryable(tmp_path):
    ledger = EventLedger(tmp_path)
    event = ledger.create("active_learning.evidence", "active_learning", project_id="literature_github_learning")
    ledger.transition(event, "running", action="read source")
    ledger.complete(event, EventSummary(
        event_id=event.event_id, status="completed", headline="外部证据已读取",
        outcome="one new mechanism", evidence_refs=["sha256:abc"], learning_delta=True,
    ))
    event_rows = [json.loads(line) for line in ledger.events_path.read_text().splitlines()]
    assert [row["record_kind"] for row in event_rows] == ["event_created", "event_transition", "event_transition"]
    assert event_rows[1]["previous_hash"] == event_rows[0]["record_hash"]
    rows = ledger.recent_summaries(series="active_learning")
    assert rows[0]["learning_delta"] is True
    assert project_summary(rows[0])["series_label"] == "外部学习"
    assert ledger.verify()["ok"] is True
    history = ledger.work_item_history(event.event_id)
    assert [row["record_kind"] for row in history] == [
        "work_item_event", "work_item_transition", "work_item_terminal",
    ]
    assert history[-1]["summary"]["headline"] == "外部证据已读取"


def test_work_item_identity_follows_application_job_and_completion_is_orthogonal(tmp_path):
    ledger = EventLedger(tmp_path)
    event = ledger.create(
        "project.job", "project", job_id="job_42", correlation_id="job_42",
    )
    assert event.work_item_id == "job_42"
    assert event.continuation_owner == "project_runtime"
    ledger.complete(event, EventSummary(
        event_id=event.event_id, status="completed", headline="本地工作完成",
        completion={
            "execution": "succeeded", "verification": "accepted",
            "notification": "skipped_by_policy", "publication": "not_requested",
        },
    ))
    terminal = ledger.work_item_history("job_42")[-1]
    assert terminal["summary"]["completion"]["notification"] == "skipped_by_policy"


def test_acceptance_events_are_auditable_but_hidden_from_default_product_feed(tmp_path):
    ledger = EventLedger(tmp_path)
    event = ledger.create(
        "project.acceptance", "project", project_id="molecular_generation",
        payload={"acceptance_run": "bounded_1"},
    )
    ledger.complete(event, EventSummary(
        event_id=event.event_id, status="failed", headline="黄金链路未通过",
    ))
    assert ledger.recent_summaries() == []
    assert ledger.recent_summaries(include_audit=True)[0]["event_id"] == event.event_id
    assert ledger.has_summary(event.event_id) is True


def test_frontend_projection_explains_molecular_negative_result_in_chinese():
    view = project_summary({
        "series": "project", "headline": "项目一轮完成",
        "outcome": (
            "molecular_method_candidate_benchmark ran; method=maxmin_fingerprint, "
            "replicate_seed=42, candidate_improved=False, scaffold_count_delta=0, "
            "fingerprint_diversity_delta=0.15, mean_qed_delta=-0.03; "
            "evidence=/mnt/e/private/report.json"
        ),
    })
    assert "MaxMin 指纹选择" in view["outcome"]
    assert "候选未优于基线，本轮不晋升" in view["outcome"]
    assert "/mnt/e" not in view["outcome"]


def test_selector_can_choose_parallel_series_but_serializes_same_key(tmp_path):
    ledger = EventLedger(tmp_path)
    summary = {
        "event_id": "source", "next_event_candidates": [
            {"event_type": "project.next", "concurrency_key": "project:02"},
            {"event_type": "learning.next", "concurrency_key": "learning:04"},
            {"event_type": "project.duplicate", "concurrency_key": "project:02"},
            {"event_type": "evolution.approve", "concurrency_key": "evolution", "requires_human": True},
        ],
    }
    decision = NextEventSelector(ledger).select([summary])
    assert [row["event_type"] for row in decision.selected] == ["project.next", "learning.next"]
    assert {row["reason"] for row in decision.rejected} == {"concurrency_key_busy", "awaiting_human_decision"}


def test_unknown_series_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        EventLedger(tmp_path).create("x", "mystery")


def test_prompt_capabilities_are_bounded_and_domain_relevant():
    registry = EventCatalog()
    for index in range(80):
        name = f"generic_{index}"
        registry.register(EventDefinition(f"project.{name}", "project", name, lambda *_a: {}))
    registry.register(EventDefinition(
        "project.molecular_docking_holdout", "project", "molecule", lambda *_a: {}))
    names = registry.names()
    assert "project.molecular_docking_holdout" in names
    assert len(names) == 81


def test_skipped_route_node_keeps_delivery_reachable(tmp_path):
    from partner.event_fabric import EventFlowController,EventFlowStore,EventFlowDefinition,FlowNode
    flow=EventFlowDefinition('conditional_test','1',(
        FlowNode('route','selector.assess_next'),
        FlowNode('continue','project.continuation_propose',('route',),when_route='continue_project'),
        FlowNode('deliver','delivery.send_text',('continue',))))
    controller=EventFlowController(EventFlowStore(tmp_path))
    state=controller.start(flow,catalog_version='test',task_id='t',project_id='p',instance_id='01')
    controller.mark_terminal(state,flow,'route',event_id='e',summary={'status':'completed','semantic_output':{'primary_route':'report'}})
    assert state.ready_node_ids==['deliver'] and state.status!='completed'
    assert state.skipped_node_ids==['continue']


@pytest.mark.parametrize('source_name,target_name', [('project_iteration','direct_answer'),('direct_answer','project_iteration'),('new_project','direct_answer')])
def test_intent_routes_unexecuted_suffix_preserving_actual_prefix(tmp_path,source_name,target_name):
    from partner.event_fabric import EventFlowController,EventFlowStore
    from partner.event_flows import build_flow_registry
    registry=build_flow_registry();source=registry.get(source_name);target=registry.get(target_name)
    store=EventFlowStore(tmp_path);controller=EventFlowController(store)
    state=controller.start(source,catalog_version='test',task_id='t',project_id='p',instance_id='01')
    for name in ['understand_1','understand_2','understand_3']:
        state.node_outputs[name]={'ok':True,'semantic_output':{'route':target_name}}
        controller.mark_terminal(state,source,name,event_id='e_'+name,summary={'status':'completed'})
    old_ids=dict(state.node_event_ids)
    controller.route_after_intent(state,source,target)
    restored=store.load(state.flow_id)
    assert restored.flow_type==target_name and restored.node_event_ids==old_ids
    expected=(['experience_prior','answer'] if target_name=='direct_answer'
              else ['round_plan','experience_prior','recall','notes_recall'])
    assert restored.ready_node_ids==expected
    assert restored.definition_history[0]['evidence_event_id']=='e_understand_3'
    controller.mark_terminal(restored,target,restored.ready_node_ids[0],event_id='next',summary={'status':'completed'})
    with pytest.raises(ValueError):controller.route_after_intent(restored,target,source)
