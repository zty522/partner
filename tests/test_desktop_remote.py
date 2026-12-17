"""Remote extension: explicit connect, PartnerHostClient reuse, SSE, no fallback."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

TOKEN = "host_remote_supersecret_token_123"


class Transport:
    """Fake Host API transport for the real PartnerHostClient."""

    def __init__(self, *, health=None, capabilities=None, submit=None, job=None,
                 events=None, fail=None):
        self.health = health if health is not None else (
            200, {"ok": True, "service": "partner-host", "version": "1.3.98", "api_version": 1})
        self.capabilities = capabilities if capabilities is not None else (
            200, {"ok": True, "version": "1.3.98", "workspace": "/remote/partner_ws",
                  "api_version": 1, "submit_modes": ["project_iteration", "direct_answer"]})
        self.submit = submit
        self.job = job
        self.events = events
        self.fail = fail
        self.calls: list[tuple[str, str, object]] = []

    def __call__(self, method, path, payload):
        self.calls.append((method, path, payload))
        if self.fail is not None:
            result = self.fail(method, path, payload)
            if isinstance(result, Exception):
                raise result
            if result is not None:
                return result
        if path == "/api/host/health":
            return self.health
        if path == "/api/host/capabilities":
            return self.capabilities
        if method == "POST" and path == "/api/host/jobs":
            return self.submit or (202, {"ok": True, "job_id": "job_abc123", "status": "queued",
                                          "api_version": 1})
        if method == "GET" and "/events" in path:
            return self.events or (200, {"ok": True, "job_id": "job_abc123",
                                          "events": [{"seq": 1, "event_type": "run_intake"}],
                                          "next_since_seq": 1})
        if method == "GET" and path.startswith("/api/host/jobs/"):
            return self.job or (200, {"ok": True, "job_id": "job_abc123", "status": "completed",
                                       "turn_reply": "done"})
        return 404, {"error": "not found"}


class SSE:
    def __init__(self, lines=None, error=None):
        self.lines = lines if lines is not None else [
            "id: 1", 'data: {"seq": 1, "event_type": "run_intake", "status": "ok"}', "",
            "id: 2", 'data: {"seq": 2, "event_type": "job_terminal", "status": "completed"}', "",
            "event: end", "data: {}", "",
        ]
        self.error = error
        self.calls: list[tuple[str, dict, float]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if self.error is not None:
            raise self.error
        return list(self.lines)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "desktop-home"
    workspace = home / "workspace"
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(home))
    monkeypatch.setenv("PARTNER_WORKSPACE", str(workspace))
    monkeypatch.delenv("PARTNER_REMOTE_HOST_TOKEN", raising=False)
    return home, workspace


def _manager(home, workspace, transport=None, sse=None, *, environ=None, token=TOKEN):
    from partner.desktop.remote import RemoteManager
    from partner.host.client import PartnerHostClient

    transport = transport or Transport()
    sse = sse or SSE()
    holders = {"client_calls": []}

    def factory(base_url, token_arg, timeout):
        holders["client_calls"].append({"base_url": base_url, "token": token_arg, "timeout": timeout})
        return PartnerHostClient(base_url, token=token_arg, timeout=timeout, transport=transport)

    manager = RemoteManager(
        home, workspace=workspace,
        environ={} if environ is None else environ,
        client_factory=factory, sse_opener=sse, timeout=5.0,
    )
    return manager, transport, sse, holders


def _all_text(root: Path) -> str:
    chunks = []
    for path in root.rglob("*"):
        if path.is_file():
            try:
                chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return "\n".join(chunks)


# ---------------------------------------------------------------------------
# base URL / loopback-only validation
# ---------------------------------------------------------------------------


def test_validate_base_url_loopback_only():
    from partner.desktop.remote import RemoteConfigError, validate_remote_base_url

    assert validate_remote_base_url("http://127.0.0.1:8766/") == "http://127.0.0.1:8766"
    assert validate_remote_base_url("http://localhost:8766") == "http://localhost:8766"
    assert validate_remote_base_url("http://[::1]:8766") == "http://[::1]:8766"
    assert validate_remote_base_url("https://127.0.0.1") == "https://127.0.0.1"
    for bad in (
        "", "ftp://127.0.0.1:1", "http://10.0.0.5:8765", "http://192.168.1.10:8765",
        "https://example.com", "http://user:pass@127.0.0.1:8765",
        "http://127.0.0.1:8765/prefix", "http://127.0.0.1:8765?x=1",
        "http://127.0.0.1:0", "http://127.0.0.1:99999", "http://127.0.0.1:8765\n",
    ):
        with pytest.raises(RemoteConfigError):
            validate_remote_base_url(bad)


# ---------------------------------------------------------------------------
# explicit states: unconfigured / disconnected / failed
# ---------------------------------------------------------------------------


def test_unconfigured_is_explicit_and_no_fallback(env):
    from partner.desktop.remote import (
        STATE_UNCONFIGURED,
        RemoteNotConfiguredError,
        reset_remote_managers,
    )

    home, workspace = env
    reset_remote_managers()
    manager, transport, sse, holders = _manager(home, workspace)
    status = manager.status()
    assert status["state"] == STATE_UNCONFIGURED
    assert status["configured"] is False
    assert status["loopback_only"] is True
    assert status["separate_workspace"] is True
    assert "not configured" in status["message"]
    assert transport.calls == [] and sse.calls == []
    assert not workspace.exists(), "status() must not create the local workspace"

    for call in (
        lambda: manager.submit("hello"),
        lambda: manager.job("job_abc123"),
        lambda: manager.events("job_abc123"),
        lambda: manager.stream_events("job_abc123"),
    ):
        with pytest.raises(RemoteNotConfiguredError) as excinfo:
            call()
        assert excinfo.value.state == STATE_UNCONFIGURED
    assert transport.calls == []
    # No silent local fallback: local workspace untouched.
    assert not workspace.exists()
    assert not (home / "remote").exists() or not any((home / "remote").rglob("*"))

    reset_remote_managers()


def test_save_profile_is_disconnected_explicitly_and_stores_no_token(env):
    from partner.desktop.remote import (
        STATE_DISCONNECTED,
        RemoteManager,
        STATE_UNCONFIGURED,
    )

    home, workspace = env
    manager, transport, sse, _holders = _manager(home, workspace)
    saved = manager.save_profile("http://127.0.0.1:8766/", profile="lab",
                                 label="lab-gpu", token=TOKEN, remember_token=True)
    assert saved["base_url"] == "http://127.0.0.1:8766"
    config_raw = (home / "config" / "remote.json").read_text(encoding="utf-8")
    config = json.loads(config_raw)
    assert config["active_profile"] == "lab"
    assert config["profiles"]["lab"]["base_url"] == "http://127.0.0.1:8766"
    assert TOKEN not in config_raw
    token_file = home / "config" / "remote.token"
    assert token_file.read_text(encoding="utf-8").strip() == TOKEN
    if os.name != "nt":
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    # Explicit: saving a profile does not auto-connect.
    status = manager.status()
    assert status["state"] == STATE_DISCONNECTED
    assert status["configured"] is True
    assert status["base_url"] == "http://127.0.0.1:8766"
    assert status["token_configured"] is True
    assert TOKEN not in json.dumps(status)
    assert transport.calls == [] and sse.calls == []
    # Operations still require an explicit connect.
    with pytest.raises(Exception) as excinfo:
        manager.submit("x")
    assert excinfo.value.state == STATE_DISCONNECTED

    # A fresh manager (process restart) reports disconnected, never auto-connects.
    fresh, fresh_transport, _sse, _h = _manager(home, workspace)
    assert fresh.status()["state"] == STATE_DISCONNECTED
    assert fresh_transport.calls == []

    # forget token via disconnect.
    disconnected = manager.disconnect(forget_token=True)
    assert disconnected["state"] == STATE_DISCONNECTED
    assert disconnected["token_configured"] is False
    assert not token_file.exists()
    assert manager.load_config()["profiles"]["lab"]["base_url"] == "http://127.0.0.1:8766"

    # Unknown profile base_url lookup is unconfigured, not fallback.
    manager2, _t2, _s2, _h2 = _manager(home / "other-home", workspace=workspace)
    assert manager2.status()["state"] == STATE_UNCONFIGURED


def test_token_precedence_explicit_env_file(env, monkeypatch):
    from partner.desktop.remote import RemoteManager

    home, workspace = env
    token_file = home / "config" / "remote.token"
    token_file.parent.mkdir(parents=True)
    token_file.write_text("from-file-token\n", encoding="utf-8")

    manager = RemoteManager(home, workspace=workspace,
                            environ={"PARTNER_REMOTE_HOST_TOKEN": "from-env-token"})
    assert manager.resolve_token() == "from-env-token"
    assert manager.resolve_token("explicit-token") == "explicit-token"

    manager_no_env = RemoteManager(home, workspace=workspace, environ={})
    assert manager_no_env.resolve_token() == "from-file-token"

    # Remembered token from an explicit connect becomes the in-memory override.
    seen = {}

    class StubClient:
        def health(self):
            return {"ok": True}

        def capabilities(self):
            return {"ok": True, "workspace": "/r"}

    def factory(base_url, token, timeout):
        seen["token"] = token
        return StubClient()

    manager_no_env._client_factory = factory
    manager_no_env.connect(base_url="http://127.0.0.1:8766", token="connect-token",
                           remember_token=False)
    assert seen["token"] == "connect-token"
    assert manager_no_env.resolve_token() == "connect-token"
    # token is never written when remember_token=False
    assert "connect-token" not in token_file.read_text(encoding="utf-8")
    assert "connect-token" not in json.dumps(manager_no_env.status())


# ---------------------------------------------------------------------------
# connect success + remote operations through PartnerHostClient
# ---------------------------------------------------------------------------


def test_connect_success_and_remote_operations_are_separate_from_local(env):
    from partner.desktop.remote import STATE_CONNECTED

    home, workspace = env
    transport = Transport()
    sse = SSE()
    manager, transport, sse, holders = _manager(home, workspace, transport=transport, sse=sse)

    status = manager.connect(base_url="http://127.0.0.1:8766/", profile="lab",
                             token=TOKEN, remember_token=True, label="gpu-box")
    assert status["state"] == STATE_CONNECTED
    assert status["configured"] is True
    assert status["profile"] == "lab"
    assert status["base_url"] == "http://127.0.0.1:8766"
    assert status["remote_workspace"] == "/remote/partner_ws"
    assert status["capabilities"]["api_version"] == 1
    assert status["health"]["service"] == "partner-host"
    assert status["cache_dir"] == str((home / "remote" / "lab").resolve())
    assert status["local_workspace"] == str(workspace)
    assert status["connected_at"]
    assert holders["client_calls"][-1]["base_url"] == "http://127.0.0.1:8766"
    assert holders["client_calls"][-1]["token"] == TOKEN
    assert transport.calls[0][1] == "/api/host/health"
    assert transport.calls[1][1] == "/api/host/capabilities"
    assert (home / "remote" / "lab").is_dir()
    assert not workspace.exists(), "remote connect/cache must not write the local workspace"

    # submit
    submitted = manager.submit("调研 X", mode="project_iteration", client="desktop-test")
    assert submitted["job_id"] == "job_abc123"
    submit_call = [c for c in transport.calls if c[0] == "POST"][-1]
    assert submit_call[2] == {"message": "调研 X", "mode": "project_iteration",
                              "client": "desktop-test"}
    cache_file = home / "remote" / "lab" / "jobs" / "job_abc123.json"
    assert cache_file.is_file()
    cache = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cache["schema"] == "partner.desktop.remote_job/v1"
    assert cache["job_id"] == "job_abc123"
    assert cache["remote_workspace"] == "/remote/partner_ws"
    assert workspace.exists() is False

    # job + events
    job = manager.job("job_abc123")
    assert job["status"] == "completed"
    events = manager.events("job_abc123", since_seq=0, limit=10)
    assert events["events"][0]["event_type"] == "run_intake"
    event_call = [c for c in transport.calls if "/events" in c[1]][-1]
    assert event_call[1].startswith("/api/host/jobs/job_abc123/events?")
    assert "since_seq=0" in event_call[1] and "limit=10" in event_call[1]

    # SSE
    stream = manager.stream_events("job_abc123")
    assert stream["ended"] is True
    assert [e["seq"] for e in stream["events"]] == [1, 2]
    assert stream["job_id"] == "job_abc123"
    sse_url, sse_headers, sse_timeout = sse.calls[-1]
    assert sse_url == "http://127.0.0.1:8766/api/host/jobs/job_abc123/events/stream"
    assert sse_headers["Authorization"] == f"Bearer {TOKEN}"
    assert sse_headers["Accept"] == "text/event-stream"
    assert sse_timeout == 5.0

    bounded = manager.stream_events("job_abc123", max_events=1)
    assert len(bounded["events"]) == 1
    assert bounded["max_events"] == 1

    # No secret ever lands in config/status/cache (token file is the only place).
    for path in (home / "config" / "remote.json", cache_file):
        assert TOKEN not in path.read_text(encoding="utf-8")
    assert TOKEN not in json.dumps(manager.status())
    assert TOKEN not in json.dumps(stream)

    # Explicit disconnect clears the live connection; cache stays separate.
    disconnected = manager.disconnect()
    assert disconnected["state"] == "disconnected"
    assert disconnected["connected_at"] == ""
    assert cache_file.is_file()
    with pytest.raises(Exception) as excinfo:
        manager.submit("after disconnect")
    assert excinfo.value.state == "disconnected"
    assert not workspace.exists()


def test_job_id_and_event_validation(env):
    from partner.desktop.remote import RemoteConfigError

    home, workspace = env
    manager, transport, sse, _h = _manager(home, workspace)
    manager.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
    for bad in ("../escape", "job-bad", "", "job_../x", "job_abc/def"):
        with pytest.raises(RemoteConfigError):
            manager.job(bad)
        with pytest.raises(RemoteConfigError):
            manager.events(bad)
        with pytest.raises(RemoteConfigError):
            manager.stream_events(bad)
    assert sse.calls == []
    with pytest.raises(RemoteConfigError):
        manager.submit("   ")
    with pytest.raises(RemoteConfigError):
        manager.events("job_abc123", since_seq="x")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# failures: explicit, no silent fallback
# ---------------------------------------------------------------------------


def test_connect_unreachable_is_failed_explicit(env):
    from partner.desktop.remote import (
        STATE_FAILED,
        RemoteConnectionError,
    )

    home, workspace = env

    def fail(method, path, payload):
        if path == "/api/host/health":
            raise ConnectionError("connection refused")
        return None

    manager, transport, _sse, _h = _manager(home, workspace, transport=Transport(fail=fail))
    with pytest.raises(RemoteConnectionError) as excinfo:
        manager.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
    assert "unreachable" in str(excinfo.value)
    assert "SSH tunnel" in str(excinfo.value) or "ssh -N" in str(excinfo.value)
    status = manager.status()
    assert status["state"] == STATE_FAILED
    assert status["configured"] is True
    assert "unreachable" in status["last_error"]
    assert "no local fallback" in status["message"]
    assert TOKEN not in json.dumps(status)
    # Subsequent operations fail explicitly and never hit the local workspace.
    with pytest.raises(RemoteConnectionError):
        manager.submit("must not fallback")
    assert not workspace.exists()
    assert [c[1] for c in transport.calls] == ["/api/host/health"]

    # Explicit reconnect with a working transport recovers.
    good, _t, _s, _hh = _manager(home, workspace)
    assert good.connect(base_url="http://127.0.0.1:8766", token=TOKEN)["state"] == "connected"


@pytest.mark.parametrize("code,expect", [(401, "rejected the host token"), (403, "rejected the host token"),
                                         (503, "no host token configured")])
def test_connect_auth_failures_are_failed_and_explicit(env, code, expect):
    from partner.desktop.remote import STATE_FAILED, RemoteAuthError, RemoteConnectionError

    home, workspace = env
    transport = Transport(capabilities=(code, {"error": "bad token"}))
    manager, _t, _s, holders = _manager(home, workspace, transport=transport)
    with pytest.raises(RemoteAuthError) as excinfo:
        manager.connect(base_url="http://127.0.0.1:8766", token="wrong-token")
    assert expect in str(excinfo.value)
    assert "wrong-token" not in str(excinfo.value)
    status = manager.status()
    assert status["state"] == STATE_FAILED
    assert status["last_error"]
    assert status["connected_at"] == ""
    assert holders["client_calls"][-1]["token"] == "wrong-token"
    with pytest.raises(RemoteConnectionError) as state_exc:
        manager.submit("x")  # failed state -> explicit error, never local fallback
    assert state_exc.value.state == "failed"
    assert "no local fallback" in str(state_exc.value)
    assert not workspace.exists()


def test_connect_is_explicit_for_non_loopback_and_unknown_state(env):
    from partner.desktop.remote import (
        STATE_FAILED,
        STATE_UNCONFIGURED,
        RemoteConfigError,
        RemoteConnectionError,
        RemoteNotConfiguredError,
        RemoteOperationError,
    )

    home, workspace = env
    manager, transport, _sse, _h = _manager(home, workspace)
    with pytest.raises(RemoteConfigError):
        manager.connect(base_url="http://10.1.2.3:8765", token=TOKEN)
    assert manager.status()["state"] == STATE_UNCONFIGURED
    assert not (home / "config" / "remote.json").exists()

    with pytest.raises(RemoteNotConfiguredError):
        manager.connect()

    # Health says ok=false => explicit failure (never local fallback).
    bad_health, _t, _s, _h2 = _manager(home, workspace, transport=Transport(
        health=(200, {"ok": False, "error": "not partner"})))
    with pytest.raises(RemoteOperationError):
        bad_health.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
    assert bad_health.status()["state"] == STATE_FAILED

    # A remote job 404 and network drop during an operation are explicit too.
    transport2 = Transport()
    transport2.fail = lambda method, path, payload: (404, {"error": "job not found"}) \
        if "/jobs/job_missing" in path else None
    manager2, _t2, _s2, _h3 = _manager(home, workspace, transport=transport2)
    manager2.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
    with pytest.raises(RemoteOperationError) as excinfo:
        manager2.job("job_missing")
    assert "not found" in str(excinfo.value)

    def drop(method, path, payload):
        if path.startswith("/api/host/jobs/"):
            raise ConnectionError("tunnel dropped")
        return None

    manager3, _t3, _s3, _h4 = _manager(home, workspace, transport=Transport(fail=drop))
    manager3.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
    with pytest.raises(RemoteConnectionError):
        manager3.job("job_abc123")
    status3 = manager3.status()
    assert status3["state"] == STATE_FAILED
    assert "tunnel dropped" in status3["last_error"]
    with pytest.raises(RemoteConnectionError):
        manager3.job("job_abc123")
    assert not workspace.exists()


def test_stream_errors_are_explicit(env):
    import urllib.error

    from partner.desktop.remote import (
        STATE_FAILED,
        RemoteAuthError,
        RemoteConnectionError,
        RemoteOperationError,
    )

    home, workspace = env
    for error, exc_type, needle in (
        (urllib.error.HTTPError("u", 401, "unauthorized", {}, None), RemoteAuthError, "401"),
        (urllib.error.HTTPError("u", 404, "not found", {}, None), RemoteOperationError, "not found"),
        (ConnectionError("sse dropped"), RemoteConnectionError, "sse dropped"),
    ):
        sse = SSE(error=error)
        manager, _t, _s, _h = _manager(home, workspace, sse=sse)
        manager.connect(base_url="http://127.0.0.1:8766", token=TOKEN)
        with pytest.raises(exc_type) as excinfo:
            manager.stream_events("job_abc123")
        assert needle in str(excinfo.value)
        assert manager.status()["state"] == STATE_FAILED
        assert not workspace.exists()


def test_profiles_isolate_cache_and_reject_bad_names(env):
    from partner.desktop.paths import DesktopPathError
    from partner.desktop.remote import RemoteManager

    home, workspace = env
    manager, _t, _s, _h = _manager(home, workspace)
    manager.connect(base_url="http://127.0.0.1:8766", profile="lab-a", token=TOKEN)
    assert manager.status()["profile"] == "lab-a"
    manager.connect(base_url="http://127.0.0.1:8767", profile="lab-b", token=TOKEN)
    assert manager.status()["profile"] == "lab-b"
    config = manager.load_config()
    assert set(config["profiles"]) == {"lab-a", "lab-b"}
    assert config["profiles"]["lab-a"]["base_url"] == "http://127.0.0.1:8766"
    assert config["profiles"]["lab-b"]["base_url"] == "http://127.0.0.1:8767"
    assert (home / "remote" / "lab-a").is_dir() and (home / "remote" / "lab-b").is_dir()

    for bad in ("../escape", "a/b", "Bad Name", "x" * 40):
        with pytest.raises(DesktopPathError):
            manager.save_profile("http://127.0.0.1:8766", profile=bad)
    # Cache lookup cannot escape remote root either.
    with pytest.raises(DesktopPathError):
        manager._cache_dir("../../escape")
    assert not (home / "escape").exists()
    # Workspace stays untouched: remote data lives only under the desktop home.
    assert not workspace.exists()
    assert str(home / "remote") in str(manager.status()["cache_dir"])


def test_get_remote_manager_caches_and_resets(env):
    from partner.desktop.remote import RemoteManager, get_remote_manager, reset_remote_managers

    home, workspace = env
    reset_remote_managers()
    first = get_remote_manager(home, workspace=workspace, environ={})
    second = get_remote_manager(home, workspace=workspace, environ={})
    assert isinstance(first, RemoteManager)
    assert first is second
    reset_remote_managers()
    third = get_remote_manager(home, workspace=workspace, environ={})
    assert third is not first
    reset_remote_managers()
