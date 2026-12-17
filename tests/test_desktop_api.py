"""``/api/desktop/*`` web API: session/CSRF, first-run, remote connect intent."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest


class StubClient:
    def __init__(self, *, health=None, capabilities=None, health_error=None):
        self._health = health if health is not None else {
            "ok": True, "service": "partner-host", "version": "1.3.98", "api_version": 1,
        }
        self._capabilities = capabilities if capabilities is not None else {
            "ok": True, "version": "1.3.98", "workspace": "/remote/partner_ws",
            "api_version": 1, "submit_modes": ["project_iteration", "direct_answer"],
        }
        self._health_error = health_error
        self.calls: list[str] = []

    def health(self):
        self.calls.append("health")
        if self._health_error is not None:
            raise self._health_error
        return self._health

    def capabilities(self):
        self.calls.append("capabilities")
        return self._capabilities


@pytest.fixture()
def desktop_app(tmp_path, monkeypatch):
    home = tmp_path / "desktop-home"
    workspace = home / "workspace"
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(home))
    monkeypatch.setenv("PARTNER_WORKSPACE", str(workspace))
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.delenv("PARTNER_REMOTE_HOST_TOKEN", raising=False)
    monkeypatch.delenv("PARTNER_HOST_TOKEN", raising=False)
    monkeypatch.delenv("PARTNER_DESKTOP_PORT", raising=False)
    monkeypatch.delenv("PARTNER_PORT", raising=False)

    from partner.desktop.remote import reset_remote_managers
    from partner.web.app import create_app
    from partner.web.desktop_api import register_desktop_routes

    reset_remote_managers()
    # create_app runs startup recovery against the workspace; the real launcher /
    # first-run init creates these dirs before starting the core.
    workspace.mkdir(parents=True, exist_ok=True)
    app = create_app(workspace_root=str(workspace))
    register_desktop_routes(app)
    # Root integration may already have registered the routes; registration is idempotent.
    register_desktop_routes(app)
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200, session.data
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    yield SimpleNamespace(app=app, client=client, home=home, workspace=workspace,
                          csrf=session.get_json()["csrf_token"])
    reset_remote_managers()


def _inject_manager(monkeypatch, desktop_app, client=None, sse=None):
    from partner.desktop.remote import RemoteManager

    client = client or StubClient()
    manager = RemoteManager(
        desktop_app.home, workspace=desktop_app.workspace, environ={},
        client_factory=lambda base_url, token, timeout: client,
        sse_opener=sse,
    )
    monkeypatch.setattr("partner.web.desktop_api._remote_manager", lambda home, ws: manager)
    return manager, client


# ---------------------------------------------------------------------------
# auth / CSRF / additive routing
# ---------------------------------------------------------------------------


def test_desktop_routes_require_session(desktop_app, monkeypatch):
    monkeypatch.delenv("PARTNER_WEB_LOCAL_AUTOLOGIN", raising=False)
    bare = desktop_app.app.test_client()
    for path in ("/api/desktop/status", "/api/desktop/first-run", "/api/desktop/remote/status"):
        response = bare.get(path)
        assert response.status_code == 401, path
        assert response.get_json()["auth"] == "session"
    # POST without CSRF is rejected by the shared before_request hook (same as other routes).
    for path in ("/api/desktop/first-run/init", "/api/desktop/remote/connect",
                 "/api/desktop/remote/disconnect"):
        response = bare.post(path, json={})
        assert response.status_code == 403, path
    # Existing routes are untouched.
    assert bare.get("/healthz").status_code == 200
    assert bare.get("/api/session").status_code == 401


def test_desktop_post_requires_csrf(desktop_app):
    bare = desktop_app.app.test_client()
    bare.get("/api/session")  # autologin session, but no X-CSRF header attached
    assert bare.post("/api/desktop/first-run/init", json={}).status_code == 403
    assert bare.post("/api/desktop/remote/connect",
                     json={"base_url": "http://127.0.0.1:8766"}).status_code == 403
    assert bare.post("/api/desktop/remote/disconnect", json={}).status_code == 403


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def test_status_snapshot_is_local_first_and_secret_free(desktop_app, monkeypatch):
    home, workspace = desktop_app.home, desktop_app.workspace
    monkeypatch.setenv("PARTNER_OPENAI_API_KEY", "sk-api-secret-111")
    monkeypatch.setenv("PARTNER_REMOTE_HOST_TOKEN", "host_secret_env_222")
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "config" / "remote.token").write_text("host_secret_file_333\n", encoding="utf-8")

    response = desktop_app.client.get("/api/desktop/status")
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["schema"] == "partner.desktop.status/v1"
    assert body["api_version"] == 1
    assert body["mode"] == "local"
    assert body["local_first"] is True
    assert body["core"]["healthy"] is True
    assert body["core"]["loopback_request"] is True
    assert body["core"]["workspace"] == str(workspace)
    assert body["workspace"] == str(workspace)
    assert body["desktop_home"] == str(home)
    assert body["paths"]["ready_file"] == str(home / "run" / "ready.json")
    assert body["first_run"]["complete"] is False
    assert "model_config" in body["first_run"]["blockers"]
    assert body["remote"]["state"] == "unconfigured"
    assert body["remote"]["configured"] is False
    assert body["launcher"]["present"] is False
    assert body["protocol"]["schema"] == "partner.desktop.launch_contract/v1"
    assert body["protocol"]["local_first"] is True
    assert body["session"]["subject_id"]

    raw = response.get_data(as_text=True)
    for secret in ("sk-api-secret-111", "host_secret_env_222", "host_secret_file_333"):
        assert secret not in raw


def test_status_includes_launcher_ready_summary(desktop_app):
    home, workspace = desktop_app.home, desktop_app.workspace
    ready = {
        "schema": "partner.desktop.ready/v1",
        "protocol_version": 1,
        "status": "ready",
        "mode": "local",
        "url": "http://127.0.0.1:8765/",
        "health_url": "http://127.0.0.1:8765/healthz",
        "port": 8765,
        "workspace": str(workspace),
        "desktop_home": str(home),
        "pid": 111,
        "web_pid": 222,
        "executor_pid": 333,
        "app_pid": 0,
        "owned": True,
        "reused_core": False,
        "first_run": {"complete": False, "blockers": ["model_config"]},
        "error": "",
    }
    (home / "run").mkdir(parents=True, exist_ok=True)
    (home / "run" / "ready.json").write_text(json.dumps(ready), encoding="utf-8")
    body = desktop_app.client.get("/api/desktop/status").get_json()
    assert body["launcher"]["present"] is True
    assert body["launcher"]["status"] == "ready"
    assert body["launcher"]["pid"] == 111
    assert body["launcher"]["web_pid"] == 222
    assert body["launcher"]["workspace_matches"] is True

    ready["workspace"] = "/some/other/workspace"
    (home / "run" / "ready.json").write_text(json.dumps(ready), encoding="utf-8")
    body = desktop_app.client.get("/api/desktop/status").get_json()
    assert body["launcher"]["workspace_matches"] is False


# ---------------------------------------------------------------------------
# first-run
# ---------------------------------------------------------------------------


def test_first_run_check_and_non_destructive_init(desktop_app):
    home, workspace = desktop_app.home, desktop_app.workspace
    check = desktop_app.client.get("/api/desktop/first-run")
    assert check.status_code == 200
    report = check.get_json()["first_run"]
    assert report["complete"] is False
    assert "model_config" in report["blockers"]
    assert not (workspace / "config").exists()
    assert not (workspace / "state" / "desktop").exists()

    # Path overrides from the request body are rejected (server-controlled paths).
    bad = desktop_app.client.post("/api/desktop/first-run/init",
                                  json={"workspace": "/tmp/evil", "home": "/tmp/evil-home"})
    assert bad.status_code == 400
    assert "server-controlled" in bad.get_json()["error"]
    assert not Path("/tmp/evil").exists()

    init = desktop_app.client.post("/api/desktop/first-run/init", json={})
    assert init.status_code == 200
    payload = init.get_json()
    assert payload["ok"] is True
    assert payload["marker_written"] is True
    assert payload["first_run"]["complete"] is False
    assert (workspace / "config" / "api.json.example").is_file()
    assert (workspace / "config" / "cua.json.example").is_file()
    assert (workspace / "state" / "desktop" / "first_run.json").is_file()
    assert (workspace / "logs").is_dir()
    assert not (workspace / "config" / "api.json").exists()

    # Second init is non-destructive.
    (workspace / "config" / "api.json").write_text(json.dumps({
        "default_provider": "p",
        "apis": {"p": {"model": "m", "base_url": "https://x/v1",
                       "api_key": "api-key-secret-xyz"}},
    }), encoding="utf-8")
    again = desktop_app.client.post("/api/desktop/first-run/init", json={})
    assert again.status_code == 200
    assert again.get_json()["marker_written"] is False
    assert again.get_json()["written"] == []
    assert again.get_json()["first_run"]["complete"] is True

    check_response = desktop_app.client.get("/api/desktop/first-run")
    check2 = check_response.get_json()["first_run"]
    assert check2["complete"] is True
    assert check2["checks"]["model_config"]["status"] == "configured"
    assert check2["checks"]["model_config"]["api_key_configured"] is True
    assert "api-key-secret-xyz" not in check_response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# remote extension: explicit status / connect intent
# ---------------------------------------------------------------------------


def test_remote_status_unconfigured_explicit(desktop_app):
    response = desktop_app.client.get("/api/desktop/remote/status")
    assert response.status_code == 200
    remote = response.get_json()["remote"]
    assert remote["state"] == "unconfigured"
    assert remote["configured"] is False
    assert "not configured" in remote["message"]
    # No auto-connect and no local workspace writes.
    assert not (desktop_app.home / "config" / "remote.json").exists()
    assert not (desktop_app.home / "remote").exists()


def test_remote_connect_unconfigured_and_invalid_base_url(desktop_app):
    response = desktop_app.client.post("/api/desktop/remote/connect", json={})
    assert response.status_code == 409
    body = response.get_json()
    assert body["ok"] is False
    assert body["remote"]["state"] == "unconfigured"
    assert "not configured" in body["error"]

    bad = desktop_app.client.post("/api/desktop/remote/connect",
                                  json={"base_url": "http://10.0.0.5:8765"})
    assert bad.status_code == 400
    body = bad.get_json()
    assert body["ok"] is False
    assert body["remote"]["state"] == "unconfigured"
    assert "loopback" in body["error"]
    assert not (desktop_app.home / "config" / "remote.json").exists()

    unknown = desktop_app.client.post("/api/desktop/remote/connect",
                                      json={"base_url": "http://127.0.0.1:8766",
                                            "home": "/tmp/evil-home"})
    assert unknown.status_code == 400
    assert "unsupported field" in unknown.get_json()["error"]


def test_remote_connect_success_never_echoes_token(desktop_app, monkeypatch):
    manager, stub = _inject_manager(monkeypatch, desktop_app)
    token = "host_remote_explicit_token_999"
    response = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8766/",
        "profile": "lab",
        "token": token,
        "remember_token": True,
        "label": "gpu-box",
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    remote = body["remote"]
    assert remote["state"] == "connected"
    assert remote["profile"] == "lab"
    assert remote["base_url"] == "http://127.0.0.1:8766"
    assert remote["remote_workspace"] == "/remote/partner_ws"
    assert remote["capabilities"]["api_version"] == 1
    assert stub.calls == ["health", "capabilities"]
    raw = response.get_data(as_text=True)
    assert token not in raw
    assert token not in (desktop_app.home / "config" / "remote.json").read_text(encoding="utf-8")
    token_file = desktop_app.home / "config" / "remote.token"
    assert token_file.read_text(encoding="utf-8").strip() == token
    if os.name != "nt":
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert remote["cache_dir"] == str((desktop_app.home / "remote" / "lab").resolve())
    # Remote data stays under the desktop home, never inside the local workspace.
    assert not (desktop_app.workspace / "remote").exists()
    assert not (desktop_app.workspace / "state" / "remote").exists()

    # status reflects the explicit connection.
    listed = desktop_app.client.get("/api/desktop/remote/status").get_json()["remote"]
    assert listed["state"] == "connected"
    assert token not in json.dumps(listed)

    # explicit disconnect
    disconnected = desktop_app.client.post("/api/desktop/remote/disconnect",
                                           json={"forget_token": True})
    assert disconnected.status_code == 200
    assert disconnected.get_json()["remote"]["state"] == "disconnected"
    assert not token_file.exists()


def test_remote_connect_auth_failure_is_explicit(desktop_app, monkeypatch):
    stub = StubClient(capabilities={"error": "invalid token", "_status": 401})
    manager, _ = _inject_manager(monkeypatch, desktop_app, client=stub)
    response = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8766", "token": "bad-token-value",
    })
    assert response.status_code == 502
    body = response.get_json()
    assert body["ok"] is False
    assert "401" in body["error"]
    assert body["remote"]["state"] == "failed"
    assert body["remote"]["last_error"]
    assert "bad-token-value" not in response.get_data(as_text=True)
    assert "no local fallback" in body["remote"]["message"]

    listed = desktop_app.client.get("/api/desktop/remote/status").get_json()["remote"]
    assert listed["state"] == "failed"
    assert "401" in listed["last_error"]
    assert not (desktop_app.workspace / "remote").exists()


def test_remote_connect_unreachable_is_explicit(desktop_app, monkeypatch):
    stub = StubClient(health_error=ConnectionError("connection refused"))
    manager, _ = _inject_manager(monkeypatch, desktop_app, client=stub)
    response = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8766",
    })
    assert response.status_code == 502
    body = response.get_json()
    assert body["ok"] is False
    assert "unreachable" in body["error"]
    assert body["remote"]["state"] == "failed"
    assert "unreachable" in body["remote"]["last_error"]
    assert body["remote"]["configured"] is True
    assert not (desktop_app.workspace / "remote").exists()


def test_remote_connect_validation(desktop_app, monkeypatch):
    manager, stub = _inject_manager(monkeypatch, desktop_app)
    bad_body = desktop_app.client.post("/api/desktop/remote/connect",
                                       json={"base_url": "http://127.0.0.1:8766",
                                             "remember_token": "yes"})
    assert bad_body.status_code == 400
    assert "remember_token" in bad_body.get_json()["error"]
    bad_timeout = desktop_app.client.post("/api/desktop/remote/connect",
                                          json={"base_url": "http://127.0.0.1:8766",
                                                "timeout": 999})
    assert bad_timeout.status_code == 400
    assert "timeout" in bad_timeout.get_json()["error"]
    assert stub.calls == []
    assert not (desktop_app.home / "config" / "remote.json").exists()


def test_remote_profiles_and_disconnect_without_config(desktop_app, monkeypatch):
    manager, stub = _inject_manager(monkeypatch, desktop_app)
    first = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8766", "profile": "lab-a",
    })
    assert first.status_code == 200
    second = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8767", "profile": "lab-b",
    })
    assert second.status_code == 200
    config = json.loads((desktop_app.home / "config" / "remote.json").read_text(encoding="utf-8"))
    assert config["active_profile"] == "lab-b"
    assert set(config["profiles"]) == {"lab-a", "lab-b"}

    bad_profile = desktop_app.client.post("/api/desktop/remote/connect", json={
        "base_url": "http://127.0.0.1:8766", "profile": "../escape",
    })
    assert bad_profile.status_code == 400
    assert not (desktop_app.home.parent / "escape").exists()

    # Disconnect works even when no profile is configured (explicit unconfigured state).
    (desktop_app.home / "config" / "remote.json").unlink()
    manager._connection = None
    manager._state = "disconnected"
    response = desktop_app.client.post("/api/desktop/remote/disconnect", json={})
    assert response.status_code == 200
    assert response.get_json()["remote"]["state"] == "unconfigured"
