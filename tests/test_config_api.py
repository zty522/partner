"""``/api/config/api`` (API 输入口): write-only keys, atomic save, immediate effect.

These tests cover the security contract the user asked for: API keys are never
echoed by any response or error, never logged, and are only ever written to
``<workspace>/config/api.json`` (mode 0600, UTF-8, atomic replace).
"""
from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

QWEN_KEY = "sk-qwen-SECRET-111"
OPENAI_KEY = "sk-openai-SECRET-222"
LEAK_KEY = "sk-LEAK-999"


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


def _seed() -> dict:
    return {
        "default_provider": "qwen",
        "llm_backend": "direct",
        "ollama": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:8b"},
        "_说明": "保留字段，不得丢失",
        "_更新时间": "2026-12-17",
        "apis": {
            "qwen": {
                "base_url": "https://qwen.example/v1",
                "model": "qwen-max",
                "api_key": QWEN_KEY,
                "备注": "主力",
                "cognitive_model": "qwen-cog",
                "enable_thinking": True,
            },
            "openai": {"base_url": "https://openai.example/v1", "model": "", "api_key": ""},
            "placeholder": {
                "base_url": "https://placeholder.example/v1",
                "model": "",
                "api_key": "PUT_YOUR_KEY_HERE",
            },
        },
    }


def _write_api(workspace: Path, data: dict) -> Path:
    config_dir = workspace / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "api.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _read_api(workspace: Path) -> dict:
    return json.loads((workspace / "config" / "api.json").read_text(encoding="utf-8"))


def _valid_entry(**extra) -> dict:
    entry = {
        "base_url": "https://qwen.example/v1",
        "model": "qwen-max",
        "api_key": "",
    }
    entry.update(extra)
    return entry


# ---------------------------------------------------------------------------
# GET: shape, never the key
# ---------------------------------------------------------------------------
def test_get_lists_providers_without_echoing_keys(web):
    _write_api(web.workspace, _seed())
    resp = web.client.get("/api/config/api")
    assert resp.status_code == 200, resp.data
    data = resp.get_json()
    assert data["default_provider"] == "qwen"
    rows = {row["name"]: row for row in data["providers"]}
    assert set(rows) == {"qwen", "openai", "placeholder"}
    assert rows["qwen"] == {
        "name": "qwen",
        "base_url": "https://qwen.example/v1",
        "model": "qwen-max",
        "api_key_configured": True,
    }
    # Empty and placeholder keys are both "not configured" (a placeholder is unusable).
    assert rows["openai"]["api_key_configured"] is False
    assert rows["placeholder"]["api_key_configured"] is False
    for row in data["providers"]:
        assert set(row) == {"name", "base_url", "model", "api_key_configured"}
    raw = resp.get_data(as_text=True)
    assert QWEN_KEY not in raw
    assert "PUT_YOUR_KEY_HERE" not in raw
    assert '"api_key"' not in raw  # only api_key_configured may appear


def test_get_missing_file_is_an_empty_registry(web):
    resp = web.client.get("/api/config/api")
    assert resp.status_code == 200
    assert resp.get_json() == {"default_provider": "", "providers": []}
    assert not (web.workspace / "config" / "api.json").exists()


def test_get_reports_unmatched_default_as_empty(web):
    data = _seed()
    data["default_provider"] = "ghost"
    _write_api(web.workspace, data)
    resp = web.client.get("/api/config/api")
    assert resp.status_code == 200
    assert resp.get_json()["default_provider"] == ""
    # Case-insensitive default matching mirrors /api/models.
    data["default_provider"] = "QWEN"
    _write_api(web.workspace, data)
    assert web.client.get("/api/config/api").get_json()["default_provider"] == "qwen"


# ---------------------------------------------------------------------------
# auth / CSRF
# ---------------------------------------------------------------------------
def test_requires_session_and_csrf(web, monkeypatch):
    _write_api(web.workspace, _seed())
    # Autologin would otherwise sign every fresh client in on its first request.
    monkeypatch.delenv("PARTNER_WEB_LOCAL_AUTOLOGIN", raising=False)
    anon = web.app.test_client()
    assert anon.get("/api/config/api").status_code == 401
    # The global CSRF gate runs before the handler, so an anonymous POST is 403.
    assert anon.post("/api/config/api", json={}).status_code in (401, 403)
    assert anon.get("/api/config/api").get_json()["error"] == "web session required"

    before = (web.workspace / "config" / "api.json").read_bytes()
    payload = {"default_provider": "qwen", "apis": {"qwen": _valid_entry(api_key="sk-new-key")}}
    web.client.environ_base.pop("HTTP_X_CSRF", None)
    try:
        resp = web.client.post("/api/config/api", json=payload)
    finally:
        web.client.environ_base["HTTP_X_CSRF"] = web.csrf
    assert resp.status_code == 403
    assert (web.workspace / "config" / "api.json").read_bytes() == before


# ---------------------------------------------------------------------------
# POST: save, key preservation, other fields preserved
# ---------------------------------------------------------------------------
def test_post_saves_and_blank_or_missing_key_keeps_stored_value(web, caplog):
    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "qwen",
        "apis": {
            # blank api_key => keep QWEN_KEY
            "qwen": _valid_entry(
                base_url="https://qwen2.example/v1", model="qwen-max-2", api_key=""
            ),
            # omitted api_key => keep "" (still unconfigured)
            "openai": {"base_url": "https://openai.example/v1", "model": "gpt-5"},
            # null api_key => keep the stored placeholder
            "placeholder": {"base_url": "https://placeholder.example/v1", "model": "m", "api_key": None},
        },
    }
    with caplog.at_level(logging.DEBUG):
        resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    data = resp.get_json()
    rows = {row["name"]: row for row in data["providers"]}
    assert rows["qwen"]["base_url"] == "https://qwen2.example/v1"
    assert rows["qwen"]["model"] == "qwen-max-2"
    assert rows["qwen"]["api_key_configured"] is True
    assert rows["openai"]["api_key_configured"] is False
    assert rows["placeholder"]["api_key_configured"] is False

    stored = _read_api(web.workspace)
    assert stored["apis"]["qwen"]["api_key"] == QWEN_KEY
    assert stored["apis"]["openai"].get("api_key", "") == ""
    assert stored["apis"]["placeholder"]["api_key"] == "PUT_YOUR_KEY_HERE"

    # Secrets never appear in the response or the logs.
    raw = resp.get_data(as_text=True)
    assert QWEN_KEY not in raw
    assert "PUT_YOUR_KEY_HERE" not in raw
    assert '"api_key"' not in raw
    assert QWEN_KEY not in caplog.text
    assert "PUT_YOUR_KEY_HERE" not in caplog.text


def test_post_sets_new_key_and_preserves_everything_else(web):
    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "qwen",
        "apis": {
            "qwen": _valid_entry(model="qwen-max-3"),
            "openai": {
                "base_url": "https://openai.example/v1",
                "model": "gpt-5",
                "api_key": OPENAI_KEY,
            },
            # "placeholder" is intentionally omitted from the payload: it must survive.
        },
    }
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    rows = {row["name"]: row for row in resp.get_json()["providers"]}
    assert rows["openai"]["api_key_configured"] is True
    assert rows["qwen"]["api_key_configured"] is True
    assert "placeholder" in rows  # unlisted existing provider preserved
    raw = resp.get_data(as_text=True)
    assert OPENAI_KEY not in raw

    path = web.workspace / "config" / "api.json"
    raw_bytes = path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "must be UTF-8 without BOM"
    text = raw_bytes.decode("utf-8")
    stored = json.loads(text)

    # New key saved; other providers' keys only in the workspace file.
    assert stored["apis"]["qwen"]["api_key"] == QWEN_KEY
    assert stored["apis"]["openai"]["api_key"] == OPENAI_KEY
    assert stored["apis"]["placeholder"]["api_key"] == "PUT_YOUR_KEY_HERE"

    # Non-provider fields preserved verbatim.
    assert stored["default_provider"] == "qwen"
    assert stored["llm_backend"] == "direct"
    assert stored["ollama"] == {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:8b"}
    assert stored["_说明"] == "保留字段，不得丢失"
    assert stored["_更新时间"] == "2026-12-17"
    assert "保留字段" in text  # readable UTF-8, not \u escapes

    # Provider-level extra fields preserved on merge.
    qwen = stored["apis"]["qwen"]
    assert qwen["备注"] == "主力"
    assert qwen["cognitive_model"] == "qwen-cog"
    assert qwen["enable_thinking"] is True
    assert qwen["model"] == "qwen-max-3"

    # File permissions + no leftover temp files.
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in path.parent.iterdir()) == ["api.json"]
    assert text.endswith("\n")


def test_post_preserves_permissions_on_overwrite(web):
    path = _write_api(web.workspace, _seed())
    if os.name != "nt":
        os.chmod(path, 0o644)
    payload = {"default_provider": "qwen", "apis": {"qwen": _valid_entry(api_key="sk-rotated-333")}}
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    assert _read_api(web.workspace)["apis"]["qwen"]["api_key"] == "sk-rotated-333"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_post_adds_provider_and_switches_default(web):
    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "deepseek",
        "apis": {
            "qwen": _valid_entry(),
            "deepseek": {
                "base_url": "https://api.deepseek.example/v1",
                "model": "deepseek-flash",
                "api_key": "sk-ds-SECRET-444",
            },
        },
    }
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    data = resp.get_json()
    assert data["default_provider"] == "deepseek"
    rows = {row["name"]: row for row in data["providers"]}
    assert rows["deepseek"] == {
        "name": "deepseek",
        "base_url": "https://api.deepseek.example/v1",
        "model": "deepseek-flash",
        "api_key_configured": True,
    }
    # Existing providers that were not in the payload are still there.
    assert {"qwen", "openai", "placeholder"}.issubset(rows)

    stored = _read_api(web.workspace)
    assert stored["default_provider"] == "deepseek"
    assert stored["apis"]["deepseek"]["api_key"] == "sk-ds-SECRET-444"
    assert stored["apis"]["qwen"]["api_key"] == QWEN_KEY


def test_post_can_repair_a_placeholder_key(web):
    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "placeholder",
        "apis": {
            "qwen": _valid_entry(),
            "placeholder": {
                "base_url": "https://placeholder.example/v1",
                "model": "real-model",
                "api_key": "sk-real-SECRET-555",
            },
        },
    }
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    rows = {row["name"]: row for row in resp.get_json()["providers"]}
    assert rows["placeholder"]["api_key_configured"] is True
    assert resp.get_json()["default_provider"] == "placeholder"
    assert _read_api(web.workspace)["apis"]["placeholder"]["api_key"] == "sk-real-SECRET-555"


def test_post_unknown_provider_case_updates_existing_entry(web):
    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "qwen",
        "apis": {
            "Qwen": _valid_entry(model="qwen-max-9"),
            "deepseek": {
                "base_url": "https://api.deepseek.example/v1",
                "model": "deepseek-flash",
                "api_key": "sk-ds-SECRET-444",
            },
        },
    }
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data
    stored = _read_api(web.workspace)
    # "Qwen" merges into the existing "qwen" block instead of creating a twin.
    assert "Qwen" not in stored["apis"]
    assert stored["apis"]["qwen"]["model"] == "qwen-max-9"
    assert stored["apis"]["qwen"]["api_key"] == QWEN_KEY
    assert stored["apis"]["qwen"]["备注"] == "主力"


# ---------------------------------------------------------------------------
# saved config is what /api/models and /api/turn read next
# ---------------------------------------------------------------------------
def test_saved_config_is_read_by_models_and_turn(web, monkeypatch):
    from partner.web import turn

    _write_api(web.workspace, _seed())
    payload = {
        "default_provider": "qwen",
        "apis": {
            "qwen": _valid_entry(model="qwen-max", api_key=""),
            "beta": {
                "base_url": "https://beta.example/v1",
                "model": "beta-model",
                "api_key": "sk-beta-SECRET-666",
            },
        },
    }
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 200, resp.data

    models = web.client.get("/api/models").get_json()
    by_model = {row["model"]: row for row in models["models"]}
    assert set(by_model) == {"qwen-max", "beta-model"}
    assert by_model["qwen-max"]["default"] is True
    assert by_model["beta-model"]["provider"] == "beta"
    assert models["default"] == "qwen-max"
    assert turn.path_for_model(web.workspace, "beta-model") == "beta"

    captured: dict = {}

    def fake_start_work(workspace, conversation_id, message_id, message, **kwargs):
        captured.update(kwargs)
        captured["workspace"] = workspace
        return "job_config_test_1"

    monkeypatch.setattr(turn, "start_work", fake_start_work)
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: {})
    turn_resp = web.client.post("/api/turn", json={"message": "你好", "model": "beta-model"})
    assert turn_resp.status_code == 200, turn_resp.data
    assert captured["provider"] == "beta"
    assert captured["model"] == "beta-model"


def test_unknown_model_is_rejected_until_saved(web, monkeypatch):
    from partner.web import turn

    _write_api(web.workspace, _seed())
    monkeypatch.setattr(turn, "start_work", lambda *a, **k: pytest.fail("must not start a job"))
    resp = web.client.post("/api/turn", json={"message": "你好", "model": "not-yet-configured"})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "unknown model"

    save = web.client.post("/api/config/api", json={
        "default_provider": "qwen",
        "apis": {
            "qwen": _valid_entry(),
            "newp": {
                "base_url": "https://newp.example/v1",
                "model": "not-yet-configured",
                "api_key": "sk-newp-SECRET-777",
            },
        },
    })
    assert save.status_code == 200, save.data
    assert turn.path_for_model(web.workspace, "not-yet-configured") == "newp"


# ---------------------------------------------------------------------------
# validation: 400 + Chinese reason, file untouched, key never echoed
# ---------------------------------------------------------------------------
_BAD_PAYLOADS = [
    ("missing_default", {"apis": {"qwen": _valid_entry()}}, "缺少 default_provider"),
    ("default_not_string", {"default_provider": 5, "apis": {"qwen": _valid_entry()}}, "default_provider 必须是字符串"),
    ("default_empty", {"default_provider": "  ", "apis": {"qwen": _valid_entry()}}, "default_provider 不能为空"),
    ("default_unknown", {"default_provider": "nope", "apis": {"qwen": _valid_entry()}}, "不在 apis 中"),
    ("missing_apis", {"default_provider": "qwen"}, "缺少 apis"),
    ("apis_not_object", {"default_provider": "qwen", "apis": []}, "apis 必须是 JSON 对象"),
    ("apis_empty", {"default_provider": "qwen", "apis": {}}, "apis 不能为空"),
    ("unknown_top_field", {"default_provider": "qwen", "apis": {"qwen": _valid_entry()}, "workspace": "/tmp"}, "不支持的字段"),
    ("provider_not_object", {"default_provider": "qwen", "apis": {"qwen": "nope"}}, "必须是 JSON 对象"),
    ("unknown_provider_field", {"default_provider": "qwen", "apis": {"qwen": {**_valid_entry(), "api_key2": LEAK_KEY}}}, "不支持的字段"),
    ("new_provider_without_base_url", {"default_provider": "qwen", "apis": {"newp": {"model": "m", "api_key": LEAK_KEY}}}, "缺少 base_url"),
    ("base_url_bad_scheme", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(base_url="ftp://x.example/v1", api_key=LEAK_KEY)}}, "http://"),
    ("base_url_with_space", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(base_url="https://x.example/v 1", api_key=LEAK_KEY)}}, "不能包含空白"),
    ("base_url_not_string", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(base_url=123, api_key=LEAK_KEY)}}, "base_url 必须是字符串"),
    ("model_not_string", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(model=123, api_key=LEAK_KEY)}}, "model 必须是字符串"),
    ("key_not_string", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(api_key=123)}}, "api_key 必须是字符串"),
    ("key_placeholder", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(api_key="PUT_YOUR_KEY_HERE")}}, "占位符"),
    ("key_with_newline", {"default_provider": "qwen", "apis": {"qwen": _valid_entry(api_key="sk-LEAK\n999")}}, "不能包含空白或换行符"),
    ("default_unconfigured", {"default_provider": "openai", "apis": {"openai": {"base_url": "https://openai.example/v1", "model": "gpt-5", "api_key": ""}}}, "未填写 api_key"),
    ("default_placeholder_key", {"default_provider": "placeholder", "apis": {"placeholder": {"base_url": "https://placeholder.example/v1", "model": "m", "api_key": ""}}}, "占位符"),
    ("default_without_model", {"default_provider": "openai", "apis": {"openai": {"base_url": "https://openai.example/v1", "model": "", "api_key": LEAK_KEY}}}, "未填写 model"),
    ("new_name_invalid", {"default_provider": "qwen", "apis": {"bad name": {"base_url": "https://n.example/v1", "model": "m", "api_key": LEAK_KEY}}}, "不合法"),
    ("new_name_collides", {"default_provider": "qwen", "apis": {
        "NewP": {"base_url": "https://n1.example/v1", "model": "m", "api_key": LEAK_KEY},
        "newp": {"base_url": "https://n2.example/v1", "model": "m", "api_key": LEAK_KEY},
    }}, "重复"),
]


@pytest.mark.parametrize(
    "payload, needle",
    [(payload, needle) for _id, payload, needle in _BAD_PAYLOADS],
    ids=[row[0] for row in _BAD_PAYLOADS],
)
def test_post_rejects_invalid_payload_without_touching_file(web, payload, needle):
    path = _write_api(web.workspace, _seed())
    before = path.read_bytes()
    resp = web.client.post("/api/config/api", json=payload)
    assert resp.status_code == 400, resp.data
    body = resp.get_data(as_text=True)
    error = resp.get_json()["error"]
    assert needle in error, error
    # A rejected save must not leak the submitted key or stored keys.
    assert LEAK_KEY not in body
    assert QWEN_KEY not in body
    assert "PUT_YOUR_KEY_HERE" not in body
    assert path.read_bytes() == before, "invalid payload must not rewrite api.json"
    assert sorted(p.name for p in path.parent.iterdir()) == ["api.json"]


def test_post_rejects_non_object_body(web):
    path = _write_api(web.workspace, _seed())
    before = path.read_bytes()
    resp = web.client.post("/api/config/api", json=["not", "an", "object"])
    assert resp.status_code == 400
    assert "请求体必须是 JSON 对象" in resp.get_json()["error"]
    resp = web.client.post(
        "/api/config/api", data="not-json", content_type="text/plain"
    )
    assert resp.status_code == 400
    assert "请求体必须是 JSON 对象" in resp.get_json()["error"]
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# broken existing file / atomic write failure
# ---------------------------------------------------------------------------
def test_invalid_existing_api_json_is_reported_not_overwritten(web):
    config_dir = web.workspace / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "api.json"
    path.write_text("{ broken json", encoding="utf-8")

    resp = web.client.get("/api/config/api")
    assert resp.status_code == 500
    assert "不是合法 JSON" in resp.get_json()["error"]

    resp = web.client.post("/api/config/api", json={
        "default_provider": "qwen",
        "apis": {"qwen": _valid_entry(api_key=LEAK_KEY)},
    })
    assert resp.status_code == 500
    body = resp.get_data(as_text=True)
    assert "不是合法 JSON" in resp.get_json()["error"]
    assert LEAK_KEY not in body
    assert path.read_text(encoding="utf-8") == "{ broken json"

    path.write_text(json.dumps(["list"]), encoding="utf-8")
    resp = web.client.get("/api/config/api")
    assert resp.status_code == 500
    assert "顶层必须是 JSON 对象" in resp.get_json()["error"]


def test_write_failure_is_atomic_and_leaves_no_temp_files(web, monkeypatch):
    path = _write_api(web.workspace, _seed())
    before = path.read_bytes()

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("partner.web.config_api.os.replace", boom)
    resp = web.client.post("/api/config/api", json={
        "default_provider": "qwen",
        "apis": {"qwen": _valid_entry(api_key=LEAK_KEY)},
    })
    assert resp.status_code == 500
    body = resp.get_data(as_text=True)
    assert "保存 config/api.json 失败" in resp.get_json()["error"]
    assert LEAK_KEY not in body
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == ["api.json"]


# ---------------------------------------------------------------------------
# repo hygiene: a real api.json must never be tracked
# ---------------------------------------------------------------------------
def test_real_api_json_is_never_tracked_in_repo():
    repo_root = Path(__file__).resolve().parents[1]
    if not (repo_root / ".git").exists():
        pytest.skip("not a git checkout")
    try:
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=str(repo_root),
            capture_output=True, text=True, check=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("git is not available")
    tracked = proc.stdout.splitlines()
    assert [p for p in tracked if Path(p).name == "api.json"] == []
    ignore_lines = [
        line.strip()
        for line in (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "config/" in ignore_lines or "/config/" in ignore_lines or "config" in ignore_lines
