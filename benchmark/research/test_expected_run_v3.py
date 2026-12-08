import json
from pathlib import Path


def test_qwen_default_resolves_from_single_api_config(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    (workspace / 'config').mkdir(parents=True)
    (workspace / 'config' / 'api.json').write_text(json.dumps({
        'default_provider': 'qwen',
        'apis': {'qwen': {'api_key': 'test-key', 'model': 'qwen-test',
                          'base_url': 'https://example.invalid/v1'}}
    }))
    home = tmp_path / 'home'; home.mkdir()
    (home / '.partner_workspace').write_text(str(workspace))
    monkeypatch.setenv('HOME', str(home))
    from partner.adapters.direct_api import _resolve_api_json
    resolved = _resolve_api_json()
    assert resolved['_provider'] == 'qwen'
    assert resolved['model'] == 'qwen-test'
    assert resolved['base_url'] == 'https://example.invalid'


def test_molecular_method_index_advances_without_job_scan(tmp_path):
    from partner.events.project import _next_molecular_method
    method, prior = _next_molecular_method(str(tmp_path))
    assert method == 'maxmin_fingerprint' and prior == []
    history = tmp_path / 'state/project_iteration/molecular_method_history.jsonl'
    history.parent.mkdir(parents=True)
    history.write_text(json.dumps({'candidate_method':'maxmin_fingerprint'}) + '\n')
    method, prior = _next_molecular_method(str(tmp_path))
    assert method == 'scaffold_round_robin'
    assert prior == ['maxmin_fingerprint']


def test_source_reading_ledger_is_hash_index(tmp_path):
    from partner.events.local_learning import _reading_ledger, _seen_source_hashes
    ledger = _reading_ledger(str(tmp_path))
    ledger.parent.mkdir(parents=True)
    ledger.write_text('\n'.join([
        json.dumps({'source_sha256':'abc', 'path':'a'}),
        'invalid', json.dumps({'source_sha256':'def', 'path':'b'})]) + '\n')
    assert _seen_source_hashes(str(tmp_path)) == {'abc', 'def'}


def test_v3_benchmark_assets_exist():
    root = Path(__file__).resolve().parents[2] / 'benchmark/studies/expected_runs/v3'
    required = {'README.md', 'EXPECTED_EFFECT_SPEC_V3.md', 'THREE_CHAIN_PROTOCOL.md',
                'SPRINT39_IMPLEMENTATION.md', 'acceptance_checklist.json',
                'expected_message_log.md', 'run_acceptance.py'}
    assert required <= {path.name for path in root.iterdir()}
    contract = json.loads((root / 'acceptance_checklist.json').read_text())
    assert set(contract['chains']) == {
        '01_project_iteration', '02_active_learning', '03_self_evolution'}
