"""HTTP API tests for `/api/data/*` (Flask test client, temp workspace)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _data_eval_fixture import build_workspace  # noqa: E402


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    ws = build_workspace(tmp_path)["workspace"]
    from partner.web.app import create_app
    from partner.web.data_api import register_data_routes

    app = create_app(workspace_root=str(ws))
    if "data_status" not in app.view_functions:  # root may already wire the routes
        register_data_routes(app)
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=ws)


def _import(web):
    resp = web.client.post("/api/data/import", json={"source": "workspace"})
    assert resp.status_code == 202, resp.data
    return resp.get_json()


def test_status_quality_import_search_lineage_export(web):
    status = web.client.get("/api/data/status").get_json()
    assert status["initialized"] is False
    assert status["schema_version_expected"] == 2

    quality = web.client.get("/api/data/quality").get_json()
    assert quality["ok"] is False
    assert quality["issue_counts"]["projection_missing"] == 1

    report = _import(web)
    assert report["records_created"] > 20
    assert report["edges_added"] > 15

    status = web.client.get("/api/data/status").get_json()
    assert status["initialized"] is True
    assert status["counts"]["records"] == report["records_created"]
    assert status["fts"]["available"] is True

    quality = web.client.get("/api/data/quality").get_json()
    assert quality["ok"] is True
    assert quality["issues"] == []

    search = web.client.get("/api/data/search?q=approval&type=job&limit=5").get_json()
    assert search["count"] >= 1
    assert {item["entity_type"] for item in search["items"]} == {"job"}
    zh = web.client.get("/api/data/search?q=子任务&limit=5").get_json()
    assert any(item["record_id"] == "message:msg_user_2" for item in zh["items"])

    record = web.client.get("/api/data/records/job:job_demo_1").get_json()
    assert record["payload"]["metadata"]["session_id"] == "sess_demo0001"
    assert record["provenance"]
    assert web.client.get("/api/data/records/job:missing").status_code == 404

    lineage = web.client.get(
        "/api/data/lineage/session:sess_demo0001?direction=down&depth=2"
    ).get_json()
    assert "tool_call:call_demo_write" in {n["record_id"] for n in lineage["nodes"]}
    assert lineage["dangling_endpoints"] == []
    assert web.client.get("/api/data/lineage/session:nope").status_code == 404
    assert web.client.get("/api/data/lineage/session:sess_demo0001?direction=sideways").status_code == 400

    exported = web.client.get("/api/data/export?format=json")
    assert exported.status_code == 200
    bundle = exported.get_json()
    assert bundle["format"] == "partner.data_platform.export/v1"
    assert bundle["redaction"] == "applied"
    serialized = json.dumps(bundle, ensure_ascii=False)
    for secret in ("alice@example.com", "sk-demo-secret", "13800138000"):
        assert secret not in serialized

    jsonl = web.client.get("/api/data/export?format=jsonl")
    assert jsonl.status_code == 200
    assert jsonl.mimetype.startswith("application/x-ndjson")
    assert "alice@example.com" not in jsonl.get_data(as_text=True)

    # API exports are always redacted; explicit raw request is rejected.
    assert web.client.get("/api/data/export?redact=0").status_code == 400


def test_backup_verify_restore_and_tamper_via_api(web, tmp_path):
    _import(web)
    manifest = web.client.post("/api/data/backup", json={"label": "api-test"}).get_json()
    assert manifest["backup_id"].startswith("bk_")
    assert manifest["redaction"] == "applied"

    backups = web.client.get("/api/data/backups").get_json()
    assert backups["count"] == 1
    assert backups["backups"][0]["backup_id"] == manifest["backup_id"]

    verify = web.client.get(f"/api/data/backups/{manifest['backup_id']}/verify")
    assert verify.status_code == 200
    assert verify.get_json()["ok"] is True

    # Restore (verify_only) does not touch the projection.
    verify_only = web.client.post("/api/data/restore", json={
        "backup_id": manifest["backup_id"], "verify_only": True,
    })
    assert verify_only.status_code == 200
    assert verify_only.get_json()["restored"] is False

    # Restore for real.
    restored = web.client.post("/api/data/restore", json={"backup_id": manifest["backup_id"]})
    assert restored.status_code == 200
    body = restored.get_json()
    assert body["ok"] is True
    assert body["post_restore"]["counts_match_manifest"] is True
    assert web.client.get("/api/data/quality").get_json()["ok"] is True

    # Tampered backup -> 422, and path traversal attempts are rejected.
    tampered_dir = Path(manifest["backup_dir"])
    (tampered_dir / "export.jsonl").write_text("{}", encoding="utf-8")
    tampered = web.client.get(f"/api/data/backups/{manifest['backup_id']}/verify")
    assert tampered.status_code == 422
    assert tampered.get_json()["ok"] is False
    bad_restore = web.client.post("/api/data/restore", json={"backup_id": manifest["backup_id"]})
    assert bad_restore.status_code == 422
    assert bad_restore.get_json()["corruption"] is True
    assert web.client.post("/api/data/restore", json={"backup_dir": "../../etc"}).status_code == 400
    assert web.client.post("/api/data/restore", json={"backup_id": "../escape"}).status_code == 400
    assert web.client.get("/api/data/backups/nope/verify").status_code == 404


def test_import_bundle_redact_retention_delete_and_migrate(web):
    _import(web)
    bundle = web.client.get("/api/data/export?format=json").get_json()
    # Re-importing the exported bundle is idempotent.
    reimport = web.client.post("/api/data/import", json={"source": "bundle", "bundle": bundle})
    assert reimport.status_code == 202
    body = reimport.get_json()
    assert body["records_created"] == 0
    assert body["records_updated"] == 0
    assert body["records_unchanged"] > 20
    assert body["edges_added"] == 0

    # Raw import via API is refused; export-redaction stays fail-closed.
    assert web.client.post("/api/data/import", json={"source": "workspace", "redact": False}).status_code == 400
    assert web.client.post("/api/data/import", json={"source": "bundle"}).status_code == 400
    assert web.client.post("/api/data/import", json={"source": "nope"}).status_code == 400

    dry = web.client.post("/api/data/retention", json={"policy": {"tool_call": 0}, "dry_run": True}).get_json()
    assert dry["selected_count"] == 3
    assert dry["deleted"]["records"] == 0
    applied = web.client.post("/api/data/retention", json={"policy": {"tool_call": 0}}).get_json()
    assert applied["deleted"]["records"] == 3
    assert web.client.get("/api/data/status").get_json()["counts"]["by_entity"].get("tool_call") is None

    # Redaction endpoint is a safe no-op on an already-clean projection.
    redact = web.client.post("/api/data/redact", json={"dry_run": True}).get_json()
    assert redact["scanned"] > 0
    assert redact["redacted_count"] == 0

    # Explicit delete.
    deleted = web.client.post("/api/data/delete", json={"record_ids": ["message:msg_user_1"]}).get_json()
    assert deleted["deleted"]["records"] == 1
    assert web.client.get("/api/data/records/message:msg_user_1").status_code == 404
    assert web.client.post("/api/data/delete", json={"record_ids": []}).status_code == 400

    # Migration endpoint is idempotent at the current schema.
    migrated = web.client.post("/api/data/migrate", json={})
    assert migrated.status_code == 200
    assert migrated.get_json()["applied"] == []
    assert web.client.post("/api/data/migrate", json={"target": 99}).status_code == 400


def test_auth_and_csrf_enforced(web, monkeypatch, tmp_path):
    # Missing CSRF header -> 403 from the global auth guard.
    client = web.app.test_client()
    client.environ_base.pop("HTTP_X_CSRF", None)
    login = client.get("/api/session")
    assert login.status_code == 200
    assert client.post("/api/data/backup", json={}).status_code == 403
    assert client.post("/api/data/import", json={"source": "workspace"}).status_code == 403

    # No browser session -> 401 from the route guard.
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "0")
    from partner.web.app import create_app
    from partner.web.data_api import register_data_routes

    app = create_app(workspace_root=str(web.workspace))
    if "data_status" not in app.view_functions:
        register_data_routes(app)
    app.config["TESTING"] = True
    anon = app.test_client()
    assert anon.get("/api/data/status").status_code == 401
    assert anon.get("/api/data/quality").status_code == 401
    assert anon.get("/api/data/export?format=json").status_code == 401
