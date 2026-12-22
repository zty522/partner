"""Freefall-engine CUA actions keep only the screenshot descriptor; the bubble
must still derive the served screenshot URL from the action id (fix14)."""
from __future__ import annotations

from partner.web.bubble_view import _collect_images, _cua_screenshot_attachments


def _cua():
    return {"actions": [{
        "action_id": "act_abc123", "app": "desktop", "action": "screenshot",
        "status": "done", "screenshot_sha256": "deadbeef",
        "screenshot": {"bytes": 1234, "path": "state/cua/artifacts/act_abc123.png"},
    }]}


def test_collect_images_derives_url_for_descriptor_only_actions():
    images = _collect_images([], [], _cua(), [])
    assert len(images) == 1
    assert images[0]["source"] == "cua"
    assert images[0]["url"].startswith("/api/cua/actions/act_abc123/screenshot")


def test_cua_screenshot_attachments_derives_url_for_descriptor_only_actions():
    atts = _cua_screenshot_attachments(_cua())
    assert len(atts) == 1
    assert atts[0]["source"] == "cua"
    assert atts[0]["url"].startswith("/api/cua/actions/act_abc123/screenshot")
    assert atts[0]["sha256"] == "deadbeef"
