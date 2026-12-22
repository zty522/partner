"""Static CUA live console contract checks (no browser/build dependency)."""
from pathlib import Path


HTML = Path(__file__).parents[1] / "partner" / "web" / "cua_live_static.html"


def test_cua_live_static_contains_required_console_controls():
    text = HTML.read_text(encoding="utf-8")
    required = (
        'data-testid="cua-live-page"',
        'data-testid="live-frame"',
        'data-testid="run-summary"',
        'data-testid="action-timeline"',
        'data-testid="cancel-button"',
        "/api/cua/live/state",
        "/api/cua/live/stream",
        "/api/cua/live/cancel",
        "new EventSource",
        "setTimeout(connect,1500)",
        "frame-meta",
    )
    for marker in required:
        assert marker in text, marker
    assert "cdn" not in text.lower()
    assert "<script src=" not in text.lower()
