"""Settings overview API (`/api/settings/*`): install/workspace info + open-folder."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200, session.data
    csrf = session.get_json()["csrf_token"]
    client.environ_base["HTTP_X_CSRF"] = csrf
    return SimpleNamespace(app=app, client=client, workspace=tmp_path, csrf=csrf)


def _write_conv(workspace: Path, conv_id: str, text: str) -> None:
    root = workspace / "conversations"
    root.mkdir(parents=True, exist_ok=True)
    payload = {
        "conversation_id": conv_id,
        "title": "t",
        "created_at": "2026-12-18T00:00:00+00:00",
        "updated_at": "2026-12-18T00:00:00+00:00",
        "messages": [{"role": "user", "text": text, "ts": "2026-12-18T00:00:00+00:00"}],
    }
    (root / f"{conv_id}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_overview_reports_install_workspace_and_conversation_storage(web, monkeypatch, tmp_path):
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(tmp_path / "desk"))
    _write_conv(web.workspace, "conv_aaaaaaaaaaaa", "hello")
    _write_conv(web.workspace, "conv_bbbbbbbbbbbb", "world")
    response = web.client.get("/api/settings/overview")
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["workspace"] == str(web.workspace)
    assert Path(body["install_dir"]).is_dir()
    assert body["desktop_home"] == str(tmp_path / "desk")
    assert body["conversations"]["path"] == str(web.workspace / "conversations")
    assert body["conversations"]["count"] == 2
    assert body["conversations"]["bytes"] > 0
    assert body["api_config"]["path"] == str(web.workspace / "config" / "api.json")
    assert body["api_config"]["present"] is False
    assert body["platform"]["python"]
    assert body["version"]


def test_desktop_home_defaults_to_workspace_parent_for_desktop_layout(web, monkeypatch):
    monkeypatch.delenv("PARTNER_DESKTOP_HOME", raising=False)
    nested = web.workspace / "workspace"
    nested.mkdir()
    from partner.web import settings_api as mod

    monkeypatch.setattr(mod, "_workspace", lambda: nested)
    body = web.client.get("/api/settings/overview").get_json()
    assert body["desktop_home"] == str(web.workspace)


def test_overview_requires_web_session(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("PARTNER_WEB_LOCAL_AUTOLOGIN", raising=False)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    response = client.get("/api/settings/overview")
    assert response.status_code in (302, 401, 403)
    if response.is_json:
        assert response.get_json().get("ok") is False


def test_open_folder_validates_target_and_reports_missing_dir(web):
    bad = web.client.post("/api/settings/open-folder", json={"target": "etc"})
    assert bad.status_code == 400
    assert "target must be one of" in bad.get_json()["error"]

    missing = web.client.post("/api/settings/open-folder", json={"target": "conversations"})
    assert missing.status_code == 200
    body = missing.get_json()
    assert body["ok"] is False
    assert "目录不存在" in body["error"]


def test_open_folder_success_is_recorded_and_headless_safe(web, monkeypatch):
    import partner.web.settings_api as mod

    called = {}

    def fake_open(path):
        called["path"] = str(path)
        return True, ""

    monkeypatch.setattr(mod, "_open_folder", fake_open)
    workspace = web.client.post("/api/settings/open-folder", json={"target": "workspace"})
    assert workspace.status_code == 200
    body = workspace.get_json()
    assert body["ok"] is True and body["opened"] is True
    assert called["path"] == str(web.workspace)
    assert body["target"] == "workspace"
