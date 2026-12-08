import json
from pathlib import Path
import pytest
from partner.runtime.domain_handoff import read_request, merge_video_result
from types import SimpleNamespace


def test_handoff_capability_is_removed_explicitly(tmp_path):
    source=tmp_path/'page.json';source.write_text('{"url":"https://www.douyin.com/video/123"}')
    request=tmp_path/'next_flow_request.json';request.write_text(json.dumps({'flow':'browser_video_learning','url':'https://www.douyin.com/video/123','source_evidence':str(source)}))
    with pytest.raises(RuntimeError,match='removed'):
        read_request(tmp_path)
    empty=tmp_path/'empty_work';empty.mkdir()
    assert read_request(empty) is None


def test_failed_child_cannot_be_verified_as_completed_video(tmp_path):
    artifact=tmp_path/'partial.json';artifact.write_text('{"captured":true}')
    parent=SimpleNamespace(node_outputs={'execute':{'semantic_output':{}}})
    child=SimpleNamespace(flow_id='child',status='failed',failed_node_ids=['transcribe'],node_outputs={'capture':{'files':[str(artifact)]}})
    merge_video_result(parent,child)
    assert not parent.node_outputs['execute']['business_delta']
    assert parent.node_outputs['execute']['semantic_output']['child_status']=='failed'


def test_nested_handoff_is_discovered_and_ambiguity_rejected(tmp_path):
    nested=tmp_path/'round';nested.mkdir()
    source=nested/'page.json';source.write_text('https://www.douyin.com/video/123')
    request=nested/'next_flow_request.json'
    request.write_text(json.dumps({'flow':'browser_video_learning','url':source.read_text(),'source_evidence':str(source)}))
    (tmp_path/'next_flow_request.json').write_text(request.read_text())
    with pytest.raises(ValueError,match='ambiguous'):read_request(tmp_path)


def test_verified_history_follows_explicit_input_across_project_names(tmp_path):
    import hashlib
    from partner.runtime.execution_context import verified_project_artifacts
    jobs=tmp_path/'state/application/jobs';jobs.mkdir(parents=True)
    flows=tmp_path/'state/event_flows';flows.mkdir(parents=True)
    artifact=tmp_path/'data.json';artifact.write_text('{"actual":40}')
    (jobs/'old.json').write_text(json.dumps({'job_id':'old','project_id':'old-name','flow_id':'f','request':'analyze /data/target.pdb'}))
    (flows/'f.json').write_text(json.dumps({'node_outputs':{'verify':{'semantic_output':{'evidence':[{'path':str(artifact),'valid':True,'sha256':hashlib.sha256(artifact.read_bytes()).hexdigest()}]}}}}))
    assert not verified_project_artifacts(tmp_path,'new-name','new')
    rows=verified_project_artifacts(tmp_path,'new-name','new',['/data/target.pdb'])
    assert len(rows)==1 and rows[0]['relation']=='same_explicit_input'
    artifact.write_text('{"changed":1}')
    assert not verified_project_artifacts(tmp_path,'new-name','new',['/data/target.pdb'])


def test_command_envelope_unwrapped_without_shell_redirection():
    from partner.adapters.adapter import DirectAdapter
    assert DirectAdapter._extract_commands('<bash><command>echo actual</command></bash>')==['echo actual']


def test_runtime_child_identity_survives_large_artifact_context():
    from partner.events._llm import event_facts
    text=event_facts({'request':'continue learning','flow_outputs':{'execute':{'semantic_output':{
        'artifact_checks':[{'path':'x'*9000}], 'child_flow_id':'actual-child-flow', 'child_status':'completed'}}}},max_chars=1000)
    assert 'actual-child-flow' in text and 'runtime parent/child resume receipt' in text
