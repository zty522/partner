"""The bootstrap web secret must survive a core restart (fix14)."""
from __future__ import annotations


def test_web_secret_persists_across_app_instances(tmp_path, monkeypatch):
    monkeypatch.delenv("FLASK_SECRET_KEY", raising=False)
    monkeypatch.delenv("PARTNER_WEB_AUTH_SECRET", raising=False)
    from partner.web import auth
    from partner.web.app import create_app

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(auth, "_SECRET_CACHE", None)
    app1 = create_app(workspace_root=str(ws))
    secret1 = app1.config["SECRET_KEY"]
    secret_file = ws / "state" / "web_secret"
    assert secret_file.is_file()
    assert secret_file.read_text(encoding="utf-8").strip() == secret1

    # Simulate a restart: no env secret, fresh process cache.
    monkeypatch.delenv("FLASK_SECRET_KEY", raising=False)
    monkeypatch.setattr(auth, "_SECRET_CACHE", None)
    app2 = create_app(workspace_root=str(ws))
    assert app2.config["SECRET_KEY"] == secret1


def test_web_secret_prefers_explicit_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_SECRET_KEY", "explicit-test-secret")
    from partner.web.app import create_app

    ws = tmp_path / "ws"
    ws.mkdir()
    app = create_app(workspace_root=str(ws))
    assert app.config["SECRET_KEY"] == "explicit-test-secret"
    assert not (ws / "state" / "web_secret").exists()
