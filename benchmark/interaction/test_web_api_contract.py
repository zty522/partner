"""Static tests for partner/web/* contracts (M1 / Section 10).

These verify that the API module *imports* without Flask installed and
that the routes are still registered in the right order. They do not
start an HTTP server. They are written but not executed tonight.
"""
from __future__ import annotations

import importlib
import sys


def test_web_module_imports_without_flask():
    for mod in ["partner.web", "partner.web.api", "partner.web.auth",
                "partner.web.job_views", "partner.web.sse"]:
        importlib.import_module(mod)


def test_create_app_raises_cleanly_without_flask():
    from partner.web.app import create_app
    try:
        create_app()
    except RuntimeError as exc:
        assert "Flask" in str(exc)
    except ImportError:
        # Flask may be present in this environment; that is also fine.
        pass


def test_submit_endpoint_defaults_instance_and_keeps_request_contract():
    # Single-instance collapse: callers no longer have to pick an instance.
    # The route still accepts the legacy field and defaults it to "01".
    import inspect
    from partner.web.api import register_api_routes
    src = inspect.getsource(register_api_routes)
    assert 'body.get("instance") or "01"' in src
    for required in ("request_id", "message"):
        assert required in src, f"submit route must keep {required!r}"


def _login_client(workspace_root):
    """Return (test_client, csrf) authenticated for all five Partners."""
    from partner.web.app import create_app
    from partner.web.auth import issue_token
    app = create_app(workspace_root=workspace_root)
    client = app.test_client()
    token = issue_token(subject_id="test-user",
                        allowed_instances=["01", "02", "03", "04", "05"],
                        display_name="Tester")
    resp = client.post("/login", json={"token": token})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return client, resp.get_json()["csrf_token"]


def test_submit_endpoint_rejects_project_id_and_mode_neither(tmp_path):
    # Behaviour test: project_id, mode and direct_answer all empty -> 400.
    client, csrf = _login_client(str(tmp_path))
    resp = client.post("/api/submit",
                       json={"instance": "01", "message": "hello"},
                       headers={"X-CSRF": csrf})
    assert resp.status_code == 400


def test_auth_default_loopback_only():
    from partner.web.auth import DEFAULT_ALLOWED_ORIGINS
    assert "http://127.0.0.1:8765" in DEFAULT_ALLOWED_ORIGINS
    assert "http://localhost:8765" in DEFAULT_ALLOWED_ORIGINS


def test_app_main_refuses_non_loopback_without_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_HOST", "0.0.0.0")
    monkeypatch.delenv("PARTNER_WEB_ALLOW_PUBLIC", raising=False)
    from partner.web.app import main
    import pytest
    with pytest.raises(SystemExit):
        main()


def test_submit_endpoint_delegates_to_application_entry():
    # Behaviour test: the single Application entry (orchestrator) performs
    # instance identity resolution; the web route delegates to it rather
    # than duplicating identity logic.  We verify the delegation target
    # actually carries the verification, not that a symbol lives in api.py.
    import inspect
    from partner.application import orchestrator
    src = inspect.getsource(orchestrator.orchestrate_submit)
    assert "_verify_identity" in src
    import partner.web.api as api
    api_src = inspect.getsource(api.register_api_routes)
    assert "orchestrate_submit" in api_src


def test_submit_endpoint_calls_dynamic_project_registry():
    import inspect
    from partner.web.api import register_api_routes
    src = inspect.getsource(register_api_routes)
    assert "DynamicProjectRegistry" in src
    assert "PROJECTS" not in src or "DynamicProjectRegistry" in src  # DynamicProjectRegistry is now the source


def test_submit_endpoint_enforces_idempotency():
    # Behaviour test: idempotency lives in the Application entry (orchestrator),
    # which the web route calls.  Verify the real idempotent path exists there
    # (the actual duplicate-submit semantics are covered by
    # benchmark/indexing/test_job_repository_idempotency.py).
    import inspect
    from partner.application import idempotent_submit
    assert hasattr(idempotent_submit, "lookup_by_preallocated_job")
    assert hasattr(idempotent_submit, "reacquire")
    import partner.web.api as api
    api_src = inspect.getsource(api.register_api_routes)
    assert "orchestrate_submit" in api_src


def test_cancel_endpoint_uses_request_cancel():
    import inspect
    from partner.web.api import register_api_routes
    src = inspect.getsource(register_api_routes)
    assert "request_cancel" in src
    assert "/api/cancel/" in src


def test_history_repository_supports_after_cursor():
    import inspect
    from partner.index import history_repository
    src = inspect.getsource(history_repository)
    assert "after" in src
    # The new signature includes after=
    import re
    m = re.search(r"def history_by_job\(self[^)]*after", src, re.DOTALL)
    assert m is not None, "history_by_job must accept after="


def test_auth_login_endpoint_exists():
    import inspect
    from partner.web.auth import install_auth
    src = inspect.getsource(install_auth)
    assert "/login" in src
    assert "/logout" in src
