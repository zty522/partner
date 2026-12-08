#!/usr/bin/env python3
"""Static acceptance for the v3 infrastructure contract (no external LLM calls)."""
from __future__ import annotations
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

def main() -> int:
    checks = {}
    api = json.loads((Path('~/partner_workspace/config/api.json')).read_text())
    qwen = (api.get('apis') or {}).get('qwen') or {}
    checks['qwen_is_default'] = api.get('default_provider') == 'qwen' and bool(qwen.get('model'))
    direct = (ROOT/'partner/adapters/direct_api.py').read_text()
    runner = (ROOT/'partner/event_fabric/runner.py').read_text()
    service = (ROOT/'partner/application/service.py').read_text()
    project = (ROOT/'partner/events/project.py').read_text()
    learning = (ROOT/'partner/events/local_learning.py').read_text()
    checks.update({
        'proxy_free_persistent_session': 'session.trust_env = False' in direct and 'keep-alive' in direct,
        'model_receipt_in_event': 'model_call_receipt' in runner,
        'constraint_normalization': "['evolution_apply'] = False" in service,
        'molecular_novelty_index': 'molecular_method_history.jsonl' in project,
        'learning_source_ledger': 'source_reading_ledger.jsonl' in learning,
        'v3_machine_contract': (Path(__file__).with_name('acceptance_checklist.json')).is_file(),
    })
    result = {'benchmark_id':'partner_expected_run_v3_static', 'checks':checks,
              'passed':all(checks.values())}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['passed'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
