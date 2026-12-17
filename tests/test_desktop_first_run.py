"""Desktop first-run checks / init + path confinement (P1 desktop core)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def _home(tmp_path: Path) -> Path:
    return tmp_path / "desktop-home"


@pytest.fixture()
def desktop(tmp_path, monkeypatch):
    home = _home(tmp_path)
    workspace = home / "workspace"
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(home))
    monkeypatch.setenv("PARTNER_WORKSPACE", str(workspace))
    monkeypatch.delenv("PARTNER_REMOTE_HOST_TOKEN", raising=False)
    monkeypatch.delenv("PARTNER_HOST_TOKEN", raising=False)
    return home, workspace


# ---------------------------------------------------------------------------
# paths / confinement
# ---------------------------------------------------------------------------


def test_paths_default_layout_and_env_override(tmp_path, monkeypatch):
    from partner.desktop.paths import DesktopPaths, default_desktop_home

    monkeypatch.delenv("PARTNER_DESKTOP_HOME", raising=False)
    monkeypatch.delenv("PARTNER_WORKSPACE", raising=False)
    default = default_desktop_home({"XDG_DATA_HOME": str(tmp_path / "xdg")})
    assert str(default) == str((tmp_path / "xdg" / "partner-desktop").resolve())

    home = tmp_path / "home"
    paths = DesktopPaths.from_env(home=home, environ={})
    assert paths.home == home.resolve()
    assert paths.workspace == (home / "workspace").resolve()
    assert paths.config_dir == paths.workspace / "config"
    assert paths.remote_config == paths.home / "config" / "remote.json"
    assert paths.remote_token_file == paths.home / "config" / "remote.token"
    assert paths.ready_file == paths.home / "run" / "ready.json"
    assert paths.stop_request_file == paths.home / "run" / "stop.request"
    assert paths.log_dir == paths.workspace / "logs"
    # remote cache root is under desktop home, never the local workspace
    assert paths.remote_cache_dir("lab").parent == paths.remote_dir
    assert paths.remote_dir.is_relative_to(paths.home)


def test_paths_reject_escapes_roots_and_home(tmp_path):
    from partner.desktop.paths import (
        DesktopPathError,
        DesktopPaths,
        resolve_workspace,
        safe_join,
        sanitize_profile_name,
    )

    home = (tmp_path / "home").resolve()
    for bad in ("relative/ws", "/", str(Path.home())):
        with pytest.raises(DesktopPathError):
            resolve_workspace(home, bad, environ={})
    with pytest.raises(DesktopPathError):
        resolve_workspace(home, str(home), environ={})

    confined = tmp_path / "confined"
    (confined / "a").mkdir(parents=True)
    assert safe_join(confined, "a", "b.txt") == (confined / "a" / "b.txt").resolve()
    for bad in ("../escape", "/etc/passwd", "a/../../escape"):
        with pytest.raises(DesktopPathError):
            safe_join(confined, bad)
    with pytest.raises(DesktopPathError):
        safe_join(confined, "a\x00b")

    assert sanitize_profile_name("") == "default"
    assert sanitize_profile_name("Lab-01") == "lab-01"
    for bad in ("../x", "a/b", "has space", "UPPER!", "x" * 40):
        with pytest.raises(DesktopPathError):
            sanitize_profile_name(bad)


def test_ensure_dirs_is_non_destructive(desktop):
    from partner.desktop.paths import DesktopPaths

    home, workspace = desktop
    paths = DesktopPaths.from_env(home=home, workspace=workspace, environ={})
    created = paths.ensure_dirs()
    assert str(workspace) in created
    assert all(path.is_dir() for path in (
        paths.home, paths.workspace, paths.config_dir, paths.state_dir,
        paths.log_dir, paths.remote_dir, paths.run_dir, paths.desktop_config_dir,
    ))
    sentinel = paths.config_dir / "api.json"
    sentinel.write_text('{"keep": true}', encoding="utf-8")
    again = paths.ensure_dirs()
    assert again == []
    assert sentinel.read_text(encoding="utf-8") == '{"keep": true}'


# ---------------------------------------------------------------------------
# first-run checks
# ---------------------------------------------------------------------------


def test_first_run_missing_config_is_explicit_and_secret_free(desktop, monkeypatch):
    from partner.desktop.first_run import check_first_run

    home, workspace = desktop
    monkeypatch.setenv("PARTNER_OPENAI_API_KEY", "sk-secret-should-not-leak")
    report = check_first_run(workspace, home=home)
    assert report["schema"] == "partner.desktop.first_run/v1"
    assert report["complete"] is False
    assert "model_config" in report["blockers"]
    assert report["checks"]["model_config"]["status"] == "missing"
    assert report["checks"]["permissions"]["enabled"] is False
    assert report["checks"]["permissions"]["approval_mode"] == "manual"
    action_ids = [item["id"] for item in report["next_actions"]]
    assert "configure_model" in action_ids
    assert "init_workspace" in action_ids
    serialized = json.dumps(report, ensure_ascii=False)
    assert "sk-secret-should-not-leak" not in serialized
    assert "api_key\":" not in serialized.replace("api_key_configured", "").replace(
        "api_key_placeholder", "")


def test_init_creates_dirs_examples_and_marker_without_overwriting(desktop):
    from partner.desktop.first_run import init_first_run
    from partner.desktop.paths import DesktopPaths

    home, workspace = desktop
    paths = DesktopPaths.from_env(home=home, workspace=workspace, environ={})
    result = init_first_run(workspace, home=home)
    assert result["marker_written"] is True
    assert str(paths.config_dir / "api.json.example") in result["written"]
    assert str(paths.config_dir / "cua.json.example") in result["written"]
    assert (paths.config_dir / "api.json.example").is_file()
    assert not (paths.config_dir / "api.json").exists(), "init must not fabricate real config"
    assert paths.first_run_marker.is_file()
    marker = json.loads(paths.first_run_marker.read_text(encoding="utf-8"))
    assert marker["schema"] == "partner.desktop.first_run_marker/v1"
    assert marker["workspace"] == str(paths.workspace)
    assert marker["first_run_complete"] is False
    # dirs exist now; model still missing => still explicit blocker
    report = result["first_run"]
    assert report["complete"] is False
    assert "model_config" in report["blockers"]
    assert "first_run_not_initialized" not in report["warnings"]

    # Non-destructive: custom files + marker are preserved on repeated init.
    custom_example = paths.config_dir / "api.json.example"
    custom_example.write_text('{"custom": true}', encoding="utf-8")
    custom_cua = paths.config_dir / "cua.json"
    custom_cua.write_text('{"enabled": true, "allowed_apps": ["notepad"]}', encoding="utf-8")
    before_marker = paths.first_run_marker.read_text(encoding="utf-8")
    second = init_first_run(workspace, home=home)
    assert second["marker_written"] is False
    assert second["written"] == []
    assert custom_example.read_text(encoding="utf-8") == '{"custom": true}'
    assert custom_cua.read_text(encoding="utf-8") == '{"enabled": true, "allowed_apps": ["notepad"]}'
    assert paths.first_run_marker.read_text(encoding="utf-8") == before_marker
    assert second["first_run"]["checks"]["permissions"]["enabled"] is True
    assert second["first_run"]["checks"]["permissions"]["allowed_apps"] == ["notepad"]


def test_model_config_provider_ok_placeholder_and_ollama(desktop):
    from partner.desktop.first_run import check_first_run, check_model_config
    from partner.desktop.paths import DesktopPaths

    home, workspace = desktop
    paths = DesktopPaths.from_env(home=home, workspace=workspace, environ={})
    paths.ensure_dirs()

    api_path = paths.config_dir / "api.json"
    # Placeholder key copied from the example is reported, never treated as configured.
    api_path.write_text(json.dumps({
        "default_provider": "my-provider",
        "apis": {"my-provider": {"model": "m", "base_url": "https://x/v1",
                                 "api_key": "PUT_YOUR_KEY_HERE"}},
    }), encoding="utf-8")
    report = check_model_config(workspace)
    assert report["status"] == "incomplete"
    assert report["api_key_configured"] is False
    assert report["api_key_placeholder"] is True
    assert "api_key (placeholder)" in report["missing_fields"]

    # Valid provider config completes first run.
    api_path.write_text(json.dumps({
        "default_provider": "my-provider",
        "apis": {"my-provider": {"model": "m", "base_url": "https://x/v1",
                                 "api_key": "real-key-value"}},
    }), encoding="utf-8")
    report = check_model_config(workspace)
    assert report["status"] == "configured"
    assert report["provider"] == "my-provider"
    assert report["model"] == "m"
    assert report["api_key_configured"] is True
    full = check_first_run(workspace, home=home)
    assert full["complete"] is True
    assert "model_config" not in full["blockers"]
    assert "real-key-value" not in json.dumps(full, ensure_ascii=False)

    # Unified ollama block is also accepted.
    api_path.write_text(json.dumps({
        "ollama": {"model": "qwen3", "base_url": "http://127.0.0.1:11434/v1"},
    }), encoding="utf-8")
    report = check_model_config(workspace)
    assert report["status"] == "configured"
    assert report["mode"] == "ollama"
    assert report["model"] == "qwen3"

    # Invalid JSON fails explicitly.
    api_path.write_text("{not json", encoding="utf-8")
    invalid = check_model_config(workspace)
    assert invalid["status"] == "invalid"
    assert invalid["issues"]


def test_full_first_run_complete_after_config_and_host_token(desktop):
    from partner.desktop.first_run import check_first_run
    from partner.desktop.paths import DesktopPaths

    home, workspace = desktop
    paths = DesktopPaths.from_env(home=home, workspace=workspace, environ={})
    paths.ensure_dirs()
    (paths.config_dir / "api.json").write_text(json.dumps({
        "default_provider": "p",
        "apis": {"p": {"model": "m", "base_url": "https://x/v1", "api_key": "k"}},
    }), encoding="utf-8")
    report = check_first_run(workspace, home=home)
    assert report["complete"] is True
    assert report["checks"]["host_token"]["configured"] is False
    assert "host_token_not_configured" in report["warnings"]

    # Host token is reported as present without ever returning its value.
    token_file = paths.workspace / "state" / "host" / "token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("host_supersecret_token_value\n", encoding="utf-8")
    report = check_first_run(workspace, home=home)
    assert report["checks"]["host_token"]["configured"] is True
    assert report["checks"]["host_token"]["source"] == "file"
    assert "host_supersecret_token_value" not in json.dumps(report, ensure_ascii=False)


def test_first_run_cli_init_and_check(desktop, capsys):
    from partner.desktop.first_run import main

    home, workspace = desktop
    assert main(["--home", str(home), "--workspace", str(workspace), "--init"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["marker_written"] is True
    assert out["first_run"]["complete"] is False

    (workspace / "config" / "api.json").write_text(json.dumps({
        "default_provider": "p",
        "apis": {"p": {"model": "m", "base_url": "https://x/v1", "api_key": "k"}},
    }), encoding="utf-8")
    assert main(["--home", str(home), "--workspace", str(workspace)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["complete"] is True


def test_first_run_rejects_bad_workspace(desktop):
    from partner.desktop.first_run import main
    from partner.desktop.paths import DesktopPathError

    home, _workspace = desktop
    assert main(["--home", str(home), "--workspace", "relative-ws"]) == 2
    with pytest.raises(DesktopPathError):
        from partner.desktop.paths import resolve_workspace

        resolve_workspace(home, "relative-ws", environ={})
