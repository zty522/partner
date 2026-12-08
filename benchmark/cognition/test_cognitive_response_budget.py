from types import SimpleNamespace
import pytest
from partner.events._llm import call_model
from partner.adapters.adapter import DirectAdapter
from partner.adapters import direct_api

@pytest.mark.parametrize('bad', ['<think>only reasoning</think>', '<think>unfinished', ''])
def test_invalid_answer_retried_before_success(monkeypatch, bad):
    monkeypatch.setattr('time.sleep', lambda _: None)
    answers = iter([bad, '{"ok": true}'])
    ctx = SimpleNamespace(adapter=lambda *a, **k: next(answers))
    assert call_model(ctx, purpose='intent_synthesize', prompt='test')[0] == '{"ok": true}'

def test_truncation_is_bounded_and_not_accepted(monkeypatch):
    monkeypatch.setattr('time.sleep', lambda _: None)
    class Adapter:
        last_usage = {'finish_reason': 'length'}
        calls = 0
        def chat_once(self, *a, **k):
            self.calls += 1
            return '{"apparently_valid": true}'
    a = Adapter()
    with pytest.raises(RuntimeError, match='output truncated'):
        call_model(SimpleNamespace(adapter=a), purpose='critic', prompt='test')
    # One compact retry is enough to distinguish a transient truncation from
    # a provider/context failure without replaying the same huge prompt three
    # times during a long autonomous run.
    assert a.calls == 2

def test_direct_budget_and_usage(monkeypatch):
    budgets = []
    monkeypatch.delenv('PARTNER_COGNITIVE_MAX_TOKENS', raising=False)
    monkeypatch.setattr(direct_api, 'chat', lambda *a, **k: budgets.append(k['max_tokens']) or 'ok')
    monkeypatch.setattr(direct_api, 'get_last_usage', lambda: {'finish_reason': 'stop'})
    a = DirectAdapter('/tmp')
    a.chat_once('test', purpose='critic')
    a.chat_once('test', max_tokens=200)
    assert budgets == [8192, 200]
    assert a.last_usage == {'finish_reason': 'stop'}

def test_api_finish_reason_logged(monkeypatch):
    records = []
    monkeypatch.setattr(direct_api, '_resolve_api_json', lambda *a: {'api_key':'fixture', 'base_url':'https://example.invalid', 'model':'MiniMax-M3', '_provider':'minimax'})
    response = SimpleNamespace(status_code=200, json=lambda: {'choices':[{'message':{'content':'<think>x</think>'},'finish_reason':'length'}], 'usage':{'completion_tokens':8192}})
    monkeypatch.setattr(direct_api, '_post_hard_timeout', lambda *a, **k: response)
    monkeypatch.setattr(direct_api, '_log_api_call', lambda **k: records.append(k))
    direct_api.chat('test')
    assert direct_api.get_last_usage()['finish_reason'] == 'length'
    assert records[-1]['finish_reason'] == 'length'


def test_truncated_retry_increases_budget_with_cap(monkeypatch):
    monkeypatch.setattr('time.sleep', lambda _: None)
    class Adapter:
        last_usage = {}
        budgets = []
        def chat_once(self, *a, **k):
            self.budgets.append(k.get('max_tokens'))
            self.last_usage = {'finish_reason': 'length', 'completion_tokens': 8192} if len(self.budgets) == 1 else {'finish_reason': 'stop'}
            return '{"ok":true}'
    adapter = Adapter()
    call_model(SimpleNamespace(adapter=adapter), purpose='critic', prompt='test')
    assert adapter.budgets == [4096, 16384]


def test_hard_timeout_does_not_wait_for_network_thread(monkeypatch):
    import concurrent.futures
    shutdowns = []
    class Future:
        def result(self, timeout):
            raise concurrent.futures.TimeoutError()
    class Executor:
        def __init__(self, **kwargs): pass
        def submit(self, fn): return Future()
        def shutdown(self, **kwargs): shutdowns.append(kwargs)
    monkeypatch.setattr(concurrent.futures, 'ThreadPoolExecutor', Executor)
    assert direct_api._post_hard_timeout('https://example.invalid', {}, {}, {}, 90) is None
    assert shutdowns == [{'wait': False, 'cancel_futures': True}]
