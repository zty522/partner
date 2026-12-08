"""Regression: delivery_settle must accept schema_version=2 .sent receipts
(delivery_state/text_delivered + platform_acks HTTP 200) as proof of delivery.

The real job_391d6a8954604ed3 chain sent text with QQ HTTP-200 ACKs but
settle only checked the legacy `delivered` flag, falsely reporting
"missing delivery receipt" and blocking the whole Job although the message
and PDF had actually been delivered.
"""
import json
from pathlib import Path
from types import SimpleNamespace

from partner.events.cycle import delivery_settle


class _Folder:
    def __init__(self, root: Path):
        self.root = root

    def __call__(self, name: str) -> Path:
        return self.root / name


class _Ctx:
    def __init__(self, root: Path, origin: str = '01'):
        self.workspace = root
        self.job_id = 'job_settletest001'
        self.instance_id = origin


def _write_sent(root: Path, origin: str, flow: str, node: str,
                *, text_delivered: bool = True, state: str = 'sent',
                ack_http: int = 200) -> Path:
    out = root / 'state/application/outbound' / origin
    out.mkdir(parents=True, exist_ok=True)
    row = {
        'schema_version': 2, 'job_id': 'job_settletest001', 'to_user': 'u',
        'content': '任务已完成。', 'notification_identity': {'purpose': 'final'},
        'text_delivered': text_delivered, 'delivery_state': state,
        'created_at': '2026-10-09T16:39:27+00:00',
        'platform_acks': [{'kind': 'text', 'chunk': 1, 'http_status': ack_http,
                           'platform_message_id': 'ROBOT.msg', 'times': 1}],
        'text_chunks_delivered': 1, 'component_acks': [{'kind': 'text', 'at': 1.0}],
        'pdf_artifacts': [],
    }
    f = out / f'job_settletest001.{flow}.{node}.sent'
    f.write_text(json.dumps(row, ensure_ascii=False))
    return f


def test_settle_accepts_sent_receipt_with_text_delivered(tmp_path):
    origin = '01'
    _write_sent(tmp_path, origin, 'f1', 'final_send')
    ctx = _Ctx(tmp_path, origin)
    params = {'node_id': 'final_ack', 'job_id': 'job_settletest001',
              'flow_id': 'f1', 'origin_instance': origin,
              'flow_outputs': {}}
    out = delivery_settle(ctx, params)
    assert out.get('ok') is True, out
    so = out.get('semantic_output') or {}
    assert so.get('delivered') is True, so
    assert so.get('delivery_state') == 'sent', so


def test_settle_accepts_legacy_delivered_flag(tmp_path):
    origin = '01'
    f = _write_sent(tmp_path, origin, 'f1', 'final_send')
    row = json.loads(f.read_text())
    row.pop('delivery_state', None)
    row.pop('text_delivered', None)
    row['delivered'] = True
    f.write_text(json.dumps(row, ensure_ascii=False))
    ctx = _Ctx(tmp_path, origin)
    out = delivery_settle(ctx, {'node_id': 'final_ack', 'job_id': 'job_settletest001',
                                'flow_id': 'f1', 'origin_instance': origin,
                                'flow_outputs': {}})
    assert out.get('ok') is True, out
    assert (out.get('semantic_output') or {}).get('delivered') is True


def test_settle_still_fails_when_no_receipt_at_all(tmp_path):
    origin = '01'
    ctx = _Ctx(tmp_path, origin)
    out = delivery_settle(ctx, {'node_id': 'final_ack', 'job_id': 'job_settletest001',
                                'flow_id': 'f1', 'origin_instance': origin,
                                'flow_outputs': {}})
    assert out.get('ok') is False
    assert 'missing delivery receipt' in str(out.get('error') or '')
