"""Safety P2: integrity checks (manifest/dependencies/update sources) and the
additive ``/api/safety/*`` routes (auth, CSRF, kill switch, audit, budget,
policy explain)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.safety.integrity import (
    IntegrityChecker,
    audit_project_file,
    check_update_source,
    sha256_file,
    verify_manifest,
)
from partner.safety.service import get_safety_service, reset_safety_services
from partner.safety.secrets import audit_requirements


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Manifest verification
# ---------------------------------------------------------------------------


def _setup_release(root: Path) -> tuple[Path, dict]:
    (root / "dist").mkdir(parents=True, exist_ok=True)
    (root / "dist/app.zip").write_bytes(b"partner-release-bytes")
    (root / "dist/checksums.txt").write_text("abc  app.zip\n", encoding="utf-8")
    manifest = {
        "schema": 1,
        "version": "0.1.0",
        "artifacts": [
            {"path": "dist/app.zip", "sha256": _hash(b"partner-release-bytes"),
             "bytes": len(b"partner-release-bytes")},
            {"path": "dist/checksums.txt", "sha256": sha256_file(root / "dist/checksums.txt")},
        ],
    }
    path = root / "config/release_manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return path, manifest


def test_manifest_verify_ok_mismatch_missing_and_unsigned(tmp_path):
    root = tmp_path / "root"
    path, manifest = _setup_release(root)
    result = verify_manifest(path, root=root)
    assert result.ok is True
    assert result.artifacts == 2 and len(result.verified) == 2
    assert result.manifest_sha256 and result.version == "0.1.0"
    assert result.unsigned is True and "unsigned_manifest" in result.gaps
    assert result.errors == [] and result.missing == []
    assert result.update_sources == []
    # Tampered artifact -> mismatch, not ok.
    (root / "dist/app.zip").write_bytes(b"tampered")
    tampered = verify_manifest(path, root=root)
    assert tampered.ok is False
    assert len(tampered.mismatches) == 1
    assert tampered.mismatches[0]["path"] == "dist/app.zip"
    # Missing artifact -> reported as a gap.
    (root / "dist/app.zip").unlink()
    missing = verify_manifest(path, root=root)
    assert missing.ok is False
    assert missing.missing and missing.gaps
    assert any(gap.startswith("artifact_missing:dist/app.zip") for gap in missing.gaps)
    # Manifest with a signature field: recorded but explicitly not verified.
    manifest["signature"] = "sig-placeholder"
    signed = verify_manifest(manifest, root=root)
    assert signed.unsigned is False
    assert "signature_not_cryptographically_verified" in signed.gaps
    assert signed.warnings


def test_manifest_rejects_traversal_bad_paths_and_requires_signature(tmp_path):
    root = tmp_path / "root"
    (root / "dist").mkdir(parents=True)
    (root / "dist/a.bin").write_bytes(b"abc")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    base = {
        "schema": 1, "version": "1.0",
        "artifacts": [{"path": "dist/a.bin", "sha256": _hash(b"abc")}],
    }
    assert verify_manifest(base, root=root).ok is True
    traversal = {"schema": 1, "version": "1.0", "artifacts": [
        {"path": "../outside.bin", "sha256": _hash(b"outside")},
    ]}
    result = verify_manifest(traversal, root=root)
    assert result.ok is False and any("rejected" in e for e in result.errors)
    bad_hash = {"schema": 1, "version": "1.0", "artifacts": [
        {"path": "dist/a.bin", "sha256": "not-a-hash"},
    ]}
    assert verify_manifest(bad_hash, root=root).ok is False
    empty = {"schema": 1, "version": "1.0", "artifacts": []}
    empty_result = verify_manifest(empty, root=root)
    assert empty_result.ok is False and "manifest_empty" in empty_result.gaps
    required = verify_manifest(base, root=root, require_signature=True)
    assert required.ok is False and any("signature is required" in e for e in required.errors)
    # Duplicate paths and bytes mismatch.
    dup = {"schema": 1, "version": "1.0", "artifacts": [
        {"path": "dist/a.bin", "sha256": _hash(b"abc")},
        {"path": "dist/a.bin", "sha256": _hash(b"abc")},
    ]}
    assert verify_manifest(dup, root=root).ok is False
    size_bad = {"schema": 1, "version": "1.0", "artifacts": [
        {"path": "dist/a.bin", "sha256": _hash(b"abc"), "bytes": 999},
    ]}
    assert verify_manifest(size_bad, root=root).ok is False


def test_update_source_policy(tmp_path):
    assert check_update_source("https://releases.example.com/partner/",
                               allowed_hosts=["releases.example.com"])["ok"] is True
    assert check_update_source("https://cdn.releases.example.com/x",
                               allowed_hosts=["*.releases.example.com"])["ok"] is True
    for url, rule in (
        ("http://releases.example.com/partner/", "update_source_insecure"),
        ("https://evil.example.com/partner/", "update_source_not_allowed"),
        ("https://user:pw@releases.example.com/", "update_source_credentials"),
        ("file:///tmp/release", "update_source_insecure"),
        ("", "update_source_empty"),
    ):
        verdict = check_update_source(url, allowed_hosts=["releases.example.com"])
        assert verdict["ok"] is False and verdict["rule"] == rule, (url, verdict)
    # Empty allowlist fails closed.
    assert check_update_source("https://releases.example.com/",
                               allowed_hosts=[])["rule"] == "update_source_not_allowed"
    root = tmp_path / "root"
    _setup_release(root)
    manifest_path = root / "config/release_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["update_sources"] = ["https://releases.example.com/partner/"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert verify_manifest(manifest_path, root=root,
                           allowed_update_hosts=["releases.example.com"]).ok is True
    manifest["update_sources"] = ["http://releases.example.com/partner/"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    bad = verify_manifest(manifest_path, root=root,
                          allowed_update_hosts=["releases.example.com"])
    assert bad.ok is False and any("update source rejected" in e for e in bad.errors)


# ---------------------------------------------------------------------------
# Dependencies / IntegrityChecker
# ---------------------------------------------------------------------------


def test_integrity_checker_audits_manifest_and_project_files(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _setup_release(ws)
    (ws / "requirements.txt").write_text(
        "requests==2.31.0 --hash=sha256:" + "a" * 64 + "\n"
        "flask==3.0.0 --hash=sha256:" + "b" * 64 + "\n",
        encoding="utf-8")
    (ws / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = [\n  "aiohttp==3.9.0",\n  "PyYAML==6.0.1",\n]\n',
        encoding="utf-8")
    (ws / "config/safety.json").write_text(json.dumps({
        "integrity": {
            "allowed_sources": ["pypi.org", "files.pythonhosted.org"],
            "deny_packages": ["evilpkg"],
            "update_source_hosts": ["releases.example.com"],
            "require_hashes": True,
        },
    }), encoding="utf-8")
    checker = IntegrityChecker(ws)
    status = checker.status()
    assert status["network_used"] is False
    assert status["manifest"]["ok"] is True
    assert status["dependencies"]["ok"] is True
    assert status["dependencies"]["configured"] is True
    assert len(status["dependencies"]["files"]) == 2
    assert status["dependencies"]["lock_hashes"]
    assert "update_source_hosts_not_configured" not in status["gaps"]
    assert "unsigned_manifest" in status["gaps"]
    assert "not implemented" in status["signature_verification"]

    # Add a denied / untrusted dependency -> checker reports failure.
    (ws / "requirements.txt").write_text(
        "evilpkg==1.0.0\n"
        "pkg @ https://evil.example/pkg.whl\n"
        "--index-url http://pypi.org/simple\n",
        encoding="utf-8")
    bad = checker.audit_dependencies()
    assert bad["ok"] is False
    rules = {item["rule"] for item in bad["findings"]}
    assert "dependency_denied_package" in rules
    assert "dependency_untrusted_source" in rules
    assert "dependency_index_untrusted" in rules

    # Missing project files / manifest are gaps, not success.
    empty_ws = tmp_path / "empty"
    empty_ws.mkdir()
    empty = IntegrityChecker(empty_ws).status()
    assert empty["manifest"]["configured"] is False
    assert "release_manifest_missing" in empty["gaps"]
    assert "dependency_manifests_missing" in empty["gaps"]
    assert "update_source_hosts_not_configured" in empty["gaps"]
    assert empty["dependencies"]["ok"] is False


def test_audit_project_file_pyproject_and_requirements(tmp_path):
    py = tmp_path / "pyproject.toml"
    py.write_text('[project]\ndependencies = ["flask==3.0.0", "requests==2.31.0"]\n', encoding="utf-8")
    result = audit_project_file(py)
    assert result["ok"] is True and result["source"] == "pyproject"
    assert set(result["packages"]) == {"flask", "requests"}
    py.write_text('[project]\ndependencies = ["evilpkg==1.0.0"]\n', encoding="utf-8")
    denied = audit_project_file(py, deny_packages=["evilpkg"])
    assert denied["ok"] is False
    req = tmp_path / "requirements.txt"
    req.write_text("requests==2.31.0 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
    assert IntegrityChecker(tmp_path).audit_dependencies()["ok"] is True
    # Direct URL to the allowed source is warning-only; untrusted is an error.
    assert audit_requirements("pkg @ https://files.pythonhosted.org/x.whl#sha256=abc")["ok"] is True
    assert audit_requirements("pkg @ https://evil.example/x.whl#sha256=abc")["ok"] is False


# ---------------------------------------------------------------------------
# Web API: /api/safety/*
# ---------------------------------------------------------------------------


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("PARTNER_HOST_TOKEN", raising=False)
    reset_safety_services()
    from partner.web.app import create_app

    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config/cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["excel"],
        "allowed_actions": ["screenshot", "click", "local_run"],
    }), encoding="utf-8")
    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    yield SimpleNamespace(app=app, client=client, workspace=tmp_path)
    reset_safety_services()


def test_safety_api_requires_web_session_and_not_host_token(web, monkeypatch):
    monkeypatch.delenv("PARTNER_WEB_LOCAL_AUTOLOGIN", raising=False)
    reset_safety_services()
    from partner.web.app import create_app

    app = create_app(workspace_root=str(web.workspace))
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.get("/api/safety/status").status_code == 401
    assert client.get("/api/safety/audit").status_code == 401
    assert client.get("/api/safety/kill-switch").status_code == 401
    # A host token is not a web session.
    r = client.get("/api/safety/status", headers={"Authorization": "Bearer host_token_abc"})
    assert r.status_code == 401


def test_safety_api_status_audit_decisions_and_budget(web):
    service = get_safety_service(web.workspace)
    main = service.main_principal()
    service.authorize(main, "fs.read", "notes/a.md")
    service.authorize(main, "shell", "rm -rf /")
    service.charge("tool_call", 1, job_id="job_1", tree_id="main", principal_id="main")
    c = web.client

    status = c.get("/api/safety/status")
    assert status.status_code == 200
    body = status.get_json()
    assert body["ok"] is True and body["subject_id"] == "local-operator"
    safety = body["safety"]
    assert safety["schema"] == "safety.status.v1"
    assert safety["kill_switch"]["engaged"] is False
    assert safety["sandbox"]["os_sandbox"] is False
    assert safety["injection"]["heuristic"] is True
    assert safety["policy"]["roles"]["main"]["capabilities"]
    assert str(web.workspace) not in json.dumps(body)  # redacted
    assert "<workspace>" in safety["workspace"]

    audit = c.get("/api/safety/audit?limit=5")
    assert audit.status_code == 200
    audit_body = audit.get_json()
    assert audit_body["ok"] is True and audit_body["count"] >= 2
    assert audit_body["verify"]["ok"] is True
    assert [e["seq"] for e in audit_body["events"]] == sorted(e["seq"] for e in audit_body["events"])

    decisions = c.get("/api/safety/decisions?limit=10")
    assert decisions.status_code == 200
    rows = decisions.get_json()["decisions"]
    assert any(row["effect"] == "deny" and row["rule"] == "command_pattern" for row in rows)
    assert any(row["effect"] == "allow" and row["action"] == "fs.read" for row in rows)
    filtered = c.get("/api/safety/decisions?effect=deny")
    assert filtered.status_code == 200
    assert all(row["effect"] == "deny" for row in filtered.get_json()["decisions"])

    budget = c.get("/api/safety/budget?job_id=job_1&tree_id=main&principal_id=main")
    assert budget.status_code == 200
    b = budget.get_json()["budget"]
    assert b["usage"]["tool_call"]["job"] == 1.0
    assert b["limits"]["max_tool_calls_per_job"] == 200
    assert b["events"] >= 1

    assert c.get("/api/safety/audit?limit=9999").status_code == 400
    assert c.get("/api/safety/audit?since_seq=abc").status_code == 400
    assert c.get("/api/safety/decisions?effect=bogus").status_code == 400


def test_safety_api_policy_explain(web):
    c = web.client
    r = c.get("/api/safety/policy/explain?principal=main&action=fs.write&resource=notes/a.md")
    assert r.status_code == 200
    explained = r.get_json()["explain"]
    assert explained["decision"]["effect"] == "ask"
    assert explained["resolved_capability"] == "fs.write"
    assert "fs.write" in explained["effective_requires_approval"]
    denied = c.get("/api/safety/policy/explain?principal=main&action=shell&resource=rm+-rf+/")
    assert denied.status_code == 200
    assert denied.get_json()["explain"]["decision"]["rule"] == "command_pattern"
    cua = c.get("/api/safety/policy/explain?principal=main&action=cua&resource=excel"
                "&cua_action=local_run&approval_mode=auto")
    assert cua.status_code == 200
    assert cua.get_json()["explain"]["decision"]["rule"] == "cua_auto_approval_denied"
    # POST with a richer context.
    post = c.post("/api/safety/policy/explain", json={
        "principal": "main", "action": "network", "resource": "https://example.com/x",
        "context": {"job_id": "job_x"},
    })
    assert post.status_code == 200
    assert post.get_json()["explain"]["decision"]["effect"] == "ask"
    assert c.post("/api/safety/policy/explain", json={"principal": "main"}).status_code == 400
    assert c.get("/api/safety/policy/explain?principal=ghost&action=fs.read&resource=a").get_json()[
        "explain"]["decision"]["rule"] == "unknown_role"
    # Explain does not write an audit decision.
    assert c.get("/api/safety/decisions").get_json()["count"] == 0


def test_safety_api_kill_switch_requires_csrf_and_reason(web):
    c = web.client
    # Missing CSRF header -> 403 from the shared middleware.
    no_csrf = web.app.test_client()
    sess = no_csrf.get("/api/session")
    assert sess.status_code == 200
    blocked = no_csrf.post("/api/safety/kill-switch", json={"engage": True, "reason": "x"})
    assert blocked.status_code == 403
    # CSRF present but engaging without a reason -> 400.
    bad = c.post("/api/safety/kill-switch", json={"engage": True})
    assert bad.status_code == 400 and bad.get_json()["error"] == "reason_required"
    assert c.post("/api/safety/kill-switch", json={}).status_code == 400
    assert c.post("/api/safety/kill-switch", json={"engage": "yes"}).status_code == 400

    engaged = c.post("/api/safety/kill-switch", json={"engage": True, "reason": "stop now"})
    assert engaged.status_code == 200
    body = engaged.get_json()
    assert body["action"] == "engaged" and body["kill_switch"]["engaged"] is True
    assert body["kill_switch"]["by"] == "local-operator"
    state = c.get("/api/safety/kill-switch").get_json()["kill_switch"]
    assert state["engaged"] is True and state["reason"] == "stop now"

    # With the switch engaged, explain and actual authorization deny.
    service = get_safety_service(web.workspace)
    main = service.main_principal()
    assert service.authorize(main, "fs.read", "notes/a.md").rule == "kill_switch"
    explained = c.get("/api/safety/policy/explain?principal=main&action=fs.read&resource=notes/a.md")
    assert explained.get_json()["explain"]["decision"]["rule"] == "kill_switch"
    decision_rows = c.get("/api/safety/decisions?effect=deny").get_json()["decisions"]
    assert any(row["rule"] == "kill_switch" for row in decision_rows)

    released = c.post("/api/safety/kill-switch", json={"engage": False, "reason": "resolved"})
    assert released.status_code == 200 and released.get_json()["action"] == "released"
    assert c.get("/api/safety/kill-switch").get_json()["kill_switch"]["engaged"] is False
    events = c.get("/api/safety/audit?event_type=safety.kill_switch").get_json()["events"]
    assert [e["event_type"] for e in events] == [
        "safety.kill_switch_engaged", "safety.kill_switch_released"]
    assert events[0]["actor"] == "local-operator"
