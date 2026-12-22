"""No-model instant CUA commands: parsing, mapping and risk-gated execution."""
from __future__ import annotations

from pathlib import Path

import pytest

from partner.cua.errors import CuaError
from partner.cua.instant import (
    InstantCommand,
    is_instant,
    parse_instant,
    run_instant,
)


class FakeService:
    """Records request_action/wait_for_result calls; no config, files or bridge."""

    def __init__(self, *, status: str = "done", result: str = "", error: str = "",
                 screenshot: dict | None = None, action_id: str = "act_1",
                 raise_on_request: Exception | None = None) -> None:
        self.status = status
        self.result = result
        self.error = error
        self.screenshot = screenshot
        self.action_id = action_id
        self.raise_on_request = raise_on_request
        self.requests: list[dict] = []
        self.waited: list[str] = []

    def request_action(self, **kwargs):
        self.requests.append(kwargs)
        if self.raise_on_request is not None:
            raise self.raise_on_request
        auto = bool(kwargs.get("auto_approve"))
        return {
            "action_id": self.action_id,
            "call_id": kwargs.get("call_id"),
            "app": kwargs.get("app"),
            "action": kwargs.get("action"),
            "session_id": kwargs.get("session_id"),
            "status": "approved" if auto else "pending_approval",
        }

    def wait_for_result(self, action_id: str):
        self.waited.append(action_id)
        if self.status == "done":
            return {
                "action_id": action_id,
                "status": "done",
                "result": self.result or "ok",
                "error": "",
                "screenshot": self.screenshot,
                "screenshot_sha256": (self.screenshot or {}).get("sha256") or "",
            }
        return {
            "action_id": action_id,
            "status": self.status,
            "result": "",
            "error": self.error,
        }


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "line,expected",
    [
        ("screenshot", ("screenshot", {})),
        ("take a screenshot", ("screenshot", {})),
        ("please screenshot", ("screenshot", {})),
        ("open notepad", ("open", {"target": "notepad"})),
        ('open "notepad"', ("open", {"target": "notepad"})),
        ("launch excel", ("launch", {"target": "excel"})),
        ("open C:\\Users\\me\\report.xlsx", ("open", {"target": "C:\\Users\\me\\report.xlsx"})),
        ("open ./report.md", ("open", {"target": "./report.md"})),
        ("wait 500", ("wait", {"ms": 500})),
        ("wait 2s", ("wait", {"ms": 2000})),
        ("wait for 1.5 seconds", ("wait", {"ms": 1500})),
        ("scroll up", ("scroll", {"delta": 360, "direction": "up"})),
        ("scroll down 3", ("scroll", {"delta": 360, "direction": "down"})),
        ("scroll 100 200 0 120", ("scroll", {"x": 100, "y": 200, "delta": 120, "direction": "down"})),
        ("scroll 100 200 0 -120", ("scroll", {"x": 100, "y": 200, "delta": 120, "direction": "up"})),
        ("press ctrl+c", ("press", {"keys": "ctrl+c"})),
        ("key alt+f4", ("press", {"keys": "alt+f4"})),
        ("press ctrl + f", ("press", {"keys": "ctrl+f"})),
        ("press page up", ("press", {"keys": "pageup"})),
        ("type hello", ("type", {"text": "hello"})),
        ('type "hello world"', ("type", {"text": "hello world"})),
        ("paste 'x y'", ("paste", {"text": "x y"})),
        ("click", ("click", {"button": "left", "count": 1})),
        ("click 10 20", ("click", {"button": "left", "count": 1, "x": 10, "y": 20})),
        ("click 10 20 right x2", ("click", {"button": "right", "count": 2, "x": 10, "y": 20})),
        ("double 10 20", ("click", {"button": "left", "count": 2, "x": 10, "y": 20})),
        ("double click", ("click", {"button": "left", "count": 2})),
        ("right click 5 6", ("click", {"button": "right", "count": 1, "x": 5, "y": 6})),
    ],
)
def test_parse_instant_valid_lines(line, expected):
    command = parse_instant(line)
    assert command is not None, line
    assert isinstance(command, InstantCommand)
    assert command.name == expected[0]
    assert command.args == expected[1]
    assert command.raw == line
    assert is_instant(line) is True


@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "hello world",
        "open",
        "open the settings and turn on dark mode",
        "open the downloads folder",
        "open https://example.com",
        "type a reply to Anna",
        "type",
        "type hello\nworld",
        "wait -1",
        "wait 999999",
        "wait soon",
        "scroll left",
        "scroll 100 200 50 0",
        "press unknown_key_zzz",
        "press ctrl+",
        "click the button",
        "click 10 20 x5",
        "click 999999 1",
        "double click the button",
        "screenshot please",
    ],
)
def test_parse_instant_rejects_tasky_or_invalid_lines(line):
    assert parse_instant(line) is None
    assert is_instant(line) is False


def test_parse_is_pure_and_tolerates_quotes_and_backticks():
    command = parse_instant("`open notepad`")
    assert command is not None and command.args == {"target": "notepad"}
    command = parse_instant("please type “hi there”")
    assert command is not None and command.args == {"text": "hi there"}


def test_parse_does_not_touch_files_or_service(tmp_path: Path):
    # Parsing a path command is pure: it never checks whether the path exists.
    missing = tmp_path / "does-not-exist" / "report.md"
    command = parse_instant(f"open {missing}")
    assert command is not None and command.args == {"target": str(missing)}


# --------------------------------------------------------------------------
# instant -> CUA action, through the public run_instant API
# --------------------------------------------------------------------------
def test_auto_mode_approves_allow_action_and_returns_result():
    service = FakeService(result="captured")
    result = run_instant(
        "/unused", "screenshot", session_id="cua:msg_1", provider="test/model",
        approval_mode="auto", auto_apps=("notepad",), service=service,
    )
    assert result["ok"] is True
    assert result["status"] == "done"
    assert result["text"] == "captured"
    assert result["error"] == ""
    assert result["action"]["action_id"] == "act_1"
    assert result["risk"]["decision"] == "allow"
    assert service.waited == ["act_1"]
    request = service.requests[0]
    assert request["app"] == "desktop"
    assert request["action"] == "screenshot"
    assert request["params"] == {}
    assert request["auto_approve"] is True
    assert request["no_approval_expiry"] is False
    assert request["session_id"] == "cua:msg_1"
    assert request["model_fingerprint"] == "test/model"
    assert request["extra_apps"] == ("notepad",)


def test_manual_mode_leaves_action_pending_for_the_approval_dock():
    service = FakeService(status="pending_approval")
    result = run_instant("/unused", "screenshot", approval_mode="manual", service=service)
    assert result["ok"] is False
    assert result["status"] == "pending_approval"
    assert result["action"]["action_id"] == "act_1"
    assert result["error"] == ""
    assert "manual approval" in result["text"].lower()
    request = service.requests[0]
    assert request["auto_approve"] is False
    assert request["no_approval_expiry"] is True
    assert request["session_id"] == "cua:instant"
    assert request["model_fingerprint"] == "instant"


def test_confirm_risk_forces_manual_pending_even_in_auto_mode():
    service = FakeService(status="pending_approval")
    result = run_instant(
        "/unused", 'type "password=hunter2"', approval_mode="auto", service=service,
    )
    assert result["ok"] is False
    assert result["status"] == "pending_approval"
    assert result["risk"]["decision"] == "confirm"
    assert result["risk"]["category"] == "credentials"
    request = service.requests[0]
    assert request["auto_approve"] is False
    assert request["no_approval_expiry"] is True
    assert request["params"] == {"text": "password=hunter2"}
    # The pending action exists for the web dock; the reason is surfaced.
    assert "credential" in result["text"].lower() or "password" in result["text"].lower()


def test_exit_control_in_auto_mode_is_also_forced_to_manual():
    service = FakeService(status="pending_approval")
    result = run_instant("/unused", "press alt+f4", approval_mode="auto", service=service)
    assert result["status"] == "pending_approval"
    assert result["risk"]["category"] == "exit"
    assert service.requests[0]["auto_approve"] is False


def test_deny_is_refused_without_touching_the_service():
    service = FakeService()
    result = run_instant("/unused", 'type "rm -rf /"', approval_mode="auto", service=service)
    assert result["ok"] is False
    assert result["status"] == "refused"
    assert result["action"] is None
    assert result["error"]
    assert result["risk"]["decision"] == "deny"
    assert service.requests == []
    assert service.waited == []


def test_unparsed_line_reports_unparsed_without_a_service_call():
    service = FakeService()
    result = run_instant("/unused", "hello world", service=service)
    assert result["ok"] is False
    assert result["status"] == "unparsed"
    assert result["action"] is None
    assert result["error"] == "not an instant command"
    assert service.requests == []


def test_screenshot_result_is_surfaced_in_action():
    screenshot = {"path": "state/cua/artifacts/act_1.png", "sha256": "abc123",
                  "width": 1024, "height": 768}
    service = FakeService(result="screenshot captured", screenshot=screenshot)
    result = run_instant("/unused", "screenshot", approval_mode="auto", service=service)
    assert result["ok"] is True
    assert result["action"]["screenshot"] == screenshot
    assert result["action"]["screenshot_sha256"] == "abc123"
    assert result["text"] == "screenshot captured"


def test_failed_action_reports_status_and_error():
    service = FakeService(status="failed", error="bridge_disconnected")
    result = run_instant("/unused", "screenshot", approval_mode="auto", service=service)
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert result["error"] == "bridge_disconnected"
    assert result["text"] == "bridge_disconnected"
    assert result["action"]["action_id"] == "act_1"


def test_timed_out_and_cancelled_actions_are_reported_honestly():
    for status in ("timed_out", "cancelled", "denied", "expired"):
        service = FakeService(status=status, error=status)
        result = run_instant("/unused", "screenshot", approval_mode="auto", service=service)
        assert result["ok"] is False
        assert result["status"] == status
        assert result["error"] == status


def test_service_request_error_is_returned_structurally():
    service = FakeService(raise_on_request=CuaError("app_not_allowed", "app not allowed", 403))
    result = run_instant("/unused", "open notepad", approval_mode="auto", service=service)
    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["action"] is None
    assert "app_not_allowed" in result["error"]


def test_action_mapping_for_open_wait_scroll_press_type_click():
    cases = [
        ("open notepad", "notepad", "open", {}),
        ("launch excel", "excel", "open", {}),
        ("open C:\\Users\\me\\report.xlsx", "local", "local_open",
         {"path": "C:\\Users\\me\\report.xlsx"}),
        ("wait 2s", "desktop", "wait", {"seconds": 2.0}),
        ("scroll down 2", "desktop", "scroll", {"delta": 240, "direction": "down"}),
        ("scroll 10 20 0 120", "desktop", "scroll",
         {"delta": 120, "direction": "down", "x": 10, "y": 20}),
        ("press ctrl+c", "desktop", "key", {"key": "ctrl+c"}),
        ("type hello", "desktop", "type", {"text": "hello"}),
        ("paste hi", "desktop", "type", {"text": "hi"}),
        ("click 10 20", "desktop", "click",
         {"button": "left", "count": 1, "x": 10, "y": 20}),
        ("double 10 20", "desktop", "click",
         {"button": "left", "count": 2, "x": 10, "y": 20}),
    ]
    for line, app, action, params in cases:
        service = FakeService()
        run_instant("/unused", line, approval_mode="auto", service=service)
        request = service.requests[0]
        assert (request["app"], request["action"], request["params"]) == (app, action, params), line


def test_click_without_coordinates_targets_the_current_pointer():
    service = FakeService()
    run_instant("/unused", "click", approval_mode="auto", service=service)
    request = service.requests[0]
    assert request["action"] == "click"
    assert request["params"] == {"button": "left", "count": 1}
    assert "x" not in request["params"] and "y" not in request["params"]


def test_instant_path_never_uses_local_run():
    # The instant subset cannot execute shell commands directly.
    for line in ("run rm -rf /", "shell del /s /q C:\\", "local_run dir"):
        assert parse_instant(line) is None
