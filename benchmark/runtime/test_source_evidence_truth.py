"""Transport fixtures exercise byte provenance; these are not live web evidence."""
import hashlib
from pathlib import Path
from types import SimpleNamespace
import pytest
from partner.runtime.source_evidence import read_verified
from partner.events.active_learning import source_read


def test_changed_source_is_rejected_before_model_read(tmp_path):
    p=tmp_path/'source.txt';p.write_text('actual downloaded content')
    row={'raw_path':str(p),'text_path':str(p),'url':'https://example.org',
         'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'text_sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
    p.write_text('replacement model authored text')
    with pytest.raises(ValueError):read_verified(row)
    result=source_read(SimpleNamespace(workspace=str(tmp_path)),{'flow_outputs':{'retrieve':{'semantic_output':{'sources':[row]}}}})
    assert not result['ok']


def test_model_cannot_quote_text_missing_from_download(tmp_path,monkeypatch):
    from partner.events import active_learning
    p=tmp_path/'source.txt';p.write_text('actual downloaded content')
    row={'raw_path':str(p),'text_path':str(p),'url':'https://example.org',
         'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'text_sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
    monkeypatch.setattr(active_learning,'call_model',lambda *a,**k:('{"borrowable_cards":[{"source_url":"https://example.org","core_idea":"x","key_method":"y","transfer_points":[],"limitations":"z","quotes":["invented quote"]}]}',{}))
    result=source_read(SimpleNamespace(workspace=str(tmp_path)),{'flow_outputs':{'retrieve':{'semantic_output':{'sources':[row]}}}})
    assert not result['ok'] and 'quote' in result['error']


def test_requested_anchor_reads_relevant_section_instead_of_document_start(tmp_path):
    raw=b'<html><section id="intro">Unrelated introduction</section><dl><dt id="asyncio.wait_for">wait_for</dt><dd>Cancellation waits for the awaitable.</dd></dl></html>'
    p=tmp_path/'raw.html';p.write_bytes(raw);t=tmp_path/'text.txt';t.write_text('extracted whole document')
    row={'url':'https://docs.python.org/3/library/asyncio-task.html#asyncio.wait_for','raw_path':str(p),'text_path':str(t),
         'sha256':hashlib.sha256(raw).hexdigest(),'text_sha256':hashlib.sha256(t.read_bytes()).hexdigest(),'content_type':'text/html'}
    value=read_verified(row)
    assert 'Cancellation waits' in value['text'] and 'Unrelated' not in value['text']
    assert value['excerpt_only'] and value['selection'].startswith('requested_anchor:')


def test_scalar_quote_is_validated_as_whole_quote_not_individual_characters(tmp_path,monkeypatch):
    from partner.events import active_learning
    p=tmp_path/'source.txt';p.write_text('a b c d e')
    row={'raw_path':str(p),'text_path':str(p),'url':'https://example.org','sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'text_sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
    monkeypatch.setattr(active_learning,'call_model',lambda *a,**k:('{"borrowable_cards":[{"source_url":"https://example.org","core_idea":"x","key_method":"y","transfer_points":[],"limitations":"z","quotes":"edcba"}]}',{}))
    result=source_read(SimpleNamespace(workspace=str(tmp_path)),{'flow_outputs':{'retrieve':{'semantic_output':{'sources':[row]}}}})
    assert not result['ok'] and 'quote' in result['error']


def test_model_selects_literal_downloaded_quote_span(tmp_path,monkeypatch):
    from partner.events import active_learning
    import json
    p=tmp_path/'source.txt';p.write_text('Cancellation waits for the task. Running threads may continue.')
    row={'raw_path':str(p),'text_path':str(p),'url':'https://example.org','sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'text_sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
    monkeypatch.setattr(active_learning,'call_model',lambda *a,**k:(json.dumps({'borrowable_cards':[{'source_url':row['url'],'core_idea':'x','key_method':'y','transfer_points':[],'limitations':'z','quote_ids':['q2'],'claims':['Running threads may continue.']}]}),{}))
    result=source_read(SimpleNamespace(workspace=str(tmp_path)),{'flow_outputs':{'retrieve':{'semantic_output':{'sources':[row]}}}})
    assert result['ok'] and result['semantic_output']['borrowable_cards'][0]['quotes']==['Running threads may continue.']
