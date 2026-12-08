from types import SimpleNamespace
from partner.events.delivery import channel_route


def test_delivery_route_uses_actual_context_when_not_repeated_in_params():
    result = channel_route(SimpleNamespace(channel='web'), {})
    assert result['semantic_output']['channel'] == 'web'


def test_delivery_route_removed_channel_rejected():
    # The removed external channel must fail closed instead of silently
    # downgrading to another channel.
    result = channel_route(SimpleNamespace(channel='qq'), {})
    assert not result['ok']
    assert 'unsupported' in str(result.get('error') or '').lower()


def test_delivery_route_explicit_unsupported_channel_rejected():
    assert not channel_route(SimpleNamespace(channel='web'), {'channel':'unknown'})['ok']
