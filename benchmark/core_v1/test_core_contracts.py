from types import SimpleNamespace
import json

import pytest

from partner.core_v1.models import CandidateAction, DecisionState
from partner.core_v1.policy import Route, TriggerEvidence, route_next
from partner.core_v1.store import CoreStore


def candidate(identifier="c1"):
    return CandidateAction(identifier, "project.agent_action", "run matched experiment",
                           expected_observation="metric improves", disproof="metric does not improve",
                           success_criteria=("verified delta",))


def state(value=0.2):
    return DecisionState.create(flow_id="f", project_id="p", instance_id="01", domain="project",
                                objective="improve result", facts={"source": "fixture"},
                                numeric_features={"progress": value, "risk": 0.1})


def test_trigger_policy_separates_science_learning_and_mechanism():
    self_evolve = route_next(TriggerEvidence(
        user_authorized=True, settled=True, mechanism_defect=True,
        reproducible_defect=True, independent_evaluator=True))
    assert self_evolve.route == Route.SELF_EVOLUTION
    scientific = route_next(TriggerEvidence(
        user_authorized=True, settled=True, mechanism_defect=True,
        reproducible_defect=True, independent_evaluator=True,
        scientific_negative_result=True, new_evidence=True,
        executable_next_action=True, budget_remaining=True))
    assert scientific.route == Route.CONTINUE_PROJECT
    learning = route_next(TriggerEvidence(
        user_authorized=True, settled=True, epistemic_gap=True,
        external_evidence_can_resolve=True))
    assert learning.route == Route.ACTIVE_LEARNING


def test_candidate_normalizes_text_evidence_contract_without_crashing():
    from partner.core_v1.service import candidates_from_outputs
    candidates, selected = candidates_from_outputs({'plan': {'semantic_output': {
        'candidates': [], 'selected': {'id': 'chosen', 'event_type': 'project.agent_action',
        'parameters': {'script': 'true'}, 'success_criteria': 'file exists',
        'evidence_contract': 'JSON hash and metric'}}}}, 'project')
    assert selected == 'chosen'
    assert candidates[0].success_criteria == ('file exists',)
    assert candidates[0].evidence_contract['description'] == 'JSON hash and metric'


def test_frozen_store_is_idempotent_and_rejects_mutation(tmp_path):
    from partner.core_v1.models import CoreDecisionRecord
    record = CoreDecisionRecord.freeze(
        state=state(), selected=candidate(), candidates=(candidate(),),
        expected_effect={"delta": 1}, evaluator={"event_type": "verify"},
        failure_conditions=("no delta",), budget={"max_actions": 1},
        selection_rule="fixture", created_at="2026-09-23T00:00:00+00:00")
    store = CoreStore(tmp_path)
    path = store.save_decision(record)
    assert store.save_decision(record) == path
    changed = json.loads(path.read_text())
    changed["selection_rule"] = "tampered"
    path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError):
        store.save_decision(record)
