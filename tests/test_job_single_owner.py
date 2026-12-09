"""Regression: one live worker owns a Job; a peer must not terminalize it."""
import time

from partner.runtime.event_worker import _has_live_other_lease


def _record(owner: str, expiry: float) -> dict:
    return {"lease_owner": owner, "lease_expiry": expiry}


def test_live_other_lease_blocks_isolation():
    record = _record("shared-01-111-abc", time.time() + 60)
    assert _has_live_other_lease(record, "shared-01-222-def") is True


def test_own_lease_does_not_block():
    record = _record("shared-01-111-abc", time.time() + 60)
    assert _has_live_other_lease(record, "shared-01-111-abc") is False


def test_expired_other_lease_does_not_block():
    record = _record("shared-01-111-abc", time.time() - 5)
    assert _has_live_other_lease(record, "shared-01-222-def") is False


def test_missing_lease_does_not_block():
    assert _has_live_other_lease(None, "x") is False
    assert _has_live_other_lease({}, "x") is False


def test_unparsable_expiry_does_not_block():
    record = {"lease_owner": "shared-01-111-abc", "lease_expiry": "not-a-number"}
    assert _has_live_other_lease(record, "shared-01-222-def") is False
