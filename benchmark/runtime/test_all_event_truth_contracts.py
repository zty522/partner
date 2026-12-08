"""Adversarial contracts for the five-instance/all-Event acceptance.

Model/transport fixtures test rejection rules only; they are never live evidence.
"""
from pathlib import Path
from types import SimpleNamespace
import json
import pytest
from partner.event_fabric import build_catalog


REMOVED_SOCIAL_EVENTS = [
 'social.xhs_account_observe','social.xhs_history_read','social.xhs_style_infer',
 'social.xhs_draft_compose','social.xhs_media_prepare','social.xhs_draft_verify',
 'social.xhs_publish_verify','social.video_open','social.video_capture',
 'social.video_transcribe','social.video_frames_describe','social.video_timeline_align',
 'social.video_learning_verify']


def test_social_stage_events_are_removed_from_the_catalog():
    catalog = build_catalog()
    present = [name for name in REMOVED_SOCIAL_EVENTS if catalog.get(name) is not None]
    assert present == [], f"xhs/video entry was removed but events remain registered: {present}"


@pytest.mark.parametrize('kind',['baseline','candidate'])
def test_model_authored_probe_result_is_not_execution_evidence(tmp_path,kind):
    from partner.events.self_evolution import _execution_record
    result=_execution_record(kind)(SimpleNamespace(workspace=str(tmp_path)),{
        'flow_outputs':{'candidate':{'semantic_output':{kind+'_probe':{'result':{'exit_code':0,'executed':True}}}}}})
    assert result['semantic_output'].get('executed') is False


def test_learning_cannot_promote_from_urls_and_model_verdict(tmp_path,monkeypatch):
    from partner.events import active_learning
    monkeypatch.setattr(active_learning,'call_model',lambda *a,**k:(json.dumps({
        'decision':'promote','reason':'model says better','evidence_refs':['https://example.org/paper']}),{}))
    result=active_learning.matched_verify(SimpleNamespace(workspace=str(tmp_path)),{
        'flow_outputs':{'read':{'evidence_refs':['https://example.org/paper']}}})
    assert not result.get('learning_delta')
    assert result['semantic_output']['decision']=='inconclusive'


@pytest.mark.parametrize('event_name',['memory.habit_activate','memory.growth_confirm'])
def test_unverified_memory_cannot_be_activated(tmp_path,event_name):
    result=build_catalog().get(event_name).handler(SimpleNamespace(workspace=str(tmp_path)),{
        'record':{'content':'I always succeed','status':'active','evidence_refs':[str(tmp_path/'missing.json')]}})
    assert not result['ok']


def test_new_project_uses_actual_event_context_workspace(tmp_path,monkeypatch):
    from partner.events.interaction import project_init
    monkeypatch.setenv('PARTNER_WORKSPACE',str(tmp_path))
    result=project_init(SimpleNamespace(workspace=str(tmp_path),instance_id='04'),{
        'project_id_hint':'bounded_new_project','goal':'an explicit local test project'})
    assert result['ok'] and Path(result['semantic_output']['contract_path']).is_file()


def test_new_project_preserves_explicit_name_and_origin_owner(tmp_path,monkeypatch):
    from partner.events.interaction import project_init
    monkeypatch.setenv('PARTNER_WORKSPACE',str(tmp_path))
    result=project_init(SimpleNamespace(workspace=str(tmp_path),instance_id='shared_worker',intake_instance_id='05'),{
        'intent_contract':{'explicit_project_id':'user_named_project'},
        'flow_outputs':{'understand_3':{'semantic_output':{'project_hint':'model_renamed_it','goal':'bounded file audit'}}}})
    assert result['ok'] and result['project_id']=='user_named_project'
    assert result['semantic_output']['registry_row']['owner_instance']=='05'
    assert result['semantic_output']['registry_row']['last_instance']=='05'
    assert len(result['evidence_refs'])==2 and all(Path(p).is_file() for p in result['evidence_refs'])


def test_project_init_actual_readback_survives_selector_context(tmp_path,monkeypatch):
    import hashlib
    from partner.events.interaction import project_init
    from partner.events._llm import event_facts
    monkeypatch.setenv('PARTNER_WORKSPACE',str(tmp_path))
    result=project_init(SimpleNamespace(workspace=str(tmp_path),instance_id='04'),{
        'project_id_hint':'minimal_scope','goal':'only create a local brief'})
    assert result['ok']
    refs=result['semantic_output']['artifact_readback']
    assert len(refs)==2
    for row in refs:assert row['sha256']==hashlib.sha256(Path(row['path']).read_bytes()).hexdigest()
    facts=event_facts({'request':'only create a local brief','flow_outputs':{'init':result}},max_chars=24000)
    assert refs[0]['sha256'] in facts and 'only create a local brief' in facts
