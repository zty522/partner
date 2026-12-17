"""Operational readiness: diagnostics/redaction, privacy, licenses, recovery, manifests."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from partner.ops import diagnostics, licenses, privacy, recovery


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "state" / "application" / "jobs").mkdir(parents=True)
    (ws / "config" / "cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["desktop", "excel"],
        "allowed_actions": ["screenshot", "open"],
    }), encoding="utf-8")
    (ws / "config" / "api.json").write_text(json.dumps({
        "default_provider": "demo", "providers": {"demo": {"api_key": "sk-secret-1234567890"}},
    }), encoding="utf-8")
    return ws


def test_diagnostics_are_structured_redacted_and_offline(tmp_path):
    ws = _ws(tmp_path)
    (ws / "state" / "application" / "jobs" / "job_err.json").write_text(json.dumps({
        "job_id": "job_err", "status": "error",
        "error": "failed with Bearer abcdefghijklmnop and api_key=sk-live-secret",
        "updated_at": "2026-12-17T00:00:00Z",
    }), encoding="utf-8")
    payload = diagnostics.collect_diagnostics(ws)
    assert payload["schema_version"] == 1 and payload["app"]["name"] == "partner"
    assert payload["workspace"]["exists"] is True
    assert payload["config"]["cua"]["enabled"] is True
    assert payload["config"]["cua"]["allowed_apps"] == ["desktop", "excel"]
    assert payload["config"]["api"]["has_api_key"] is True
    raw = json.dumps(payload, ensure_ascii=False)
    assert "sk-secret-1234567890" not in raw
    assert "sk-live-secret" not in raw
    assert "Bearer abcdefghijklmnop" not in raw
    assert "event_id" not in raw  # no raw message content
    assert payload["recent_errors"] and payload["recent_errors"][0]["job_id"] == "job_err"
    target = diagnostics.write_diagnostics(ws)
    assert target.is_file()
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk["workspace"]["path"] == str(ws)


def test_privacy_defaults_off_local_only_and_message_text_opt_in(tmp_path):
    ws = _ws(tmp_path)
    status = privacy.privacy_status(ws)
    assert status["telemetry"] is False and status["network_upload"] is False
    assert privacy.record_local_event(ws, "turn", message="private text", count=1) is None
    assert not (ws / "state" / "telemetry" / "events.jsonl").exists()
    on = privacy.update_privacy(ws, telemetry=True)
    assert on["telemetry"] is True
    row = privacy.record_local_event(ws, "turn", message="private text", count=1)
    assert row is not None and "message" not in row and row["count"] == 1
    path = ws / "state" / "telemetry" / "events.jsonl"
    text = path.read_text(encoding="utf-8")
    assert "private text" not in text
    privacy.update_privacy(ws, telemetry=True, include_message_text=True)
    row2 = privacy.record_local_event(ws, "turn", message="allowed text", count=2)
    assert row2["message"] == "allowed text"
    privacy.update_privacy(ws, telemetry=False)
    assert privacy.record_local_event(ws, "turn", message="again") is None


def test_license_inventory_and_manifest_verification(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "requirements.txt").write_text("flask>=3\nrequests>=2 # http\n--extra-index-url x\n", encoding="utf-8")
    (repo / "LICENSE").write_text("Apache License\nVersion 2.0, January 2004\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "partner"\nlicense = {text = "Apache-2.0"}\n', encoding="utf-8")
    inv = licenses.build_inventory(repo)
    assert inv["project"]["license"] == "Apache-2.0"
    names = [r["name"] for r in inv["direct_dependencies"]]
    assert names == ["flask", "requests"]
    assert inv["direct_dependencies"][0]["license"] == "BSD-3-Clause"
    assert inv["unknown_licenses"] == []
    (repo / "scripts" / "a.py").write_text("print(1)\n", encoding="utf-8")
    manifest = licenses.write_manifest(repo, ["scripts/a.py", "missing.txt"], tmp_path / "manifest.json",
                                       source="local-build", extra={"version": "1.3.98"})
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert list(data["files"]) == ["scripts/a.py"]
    assert data["version"] == "1.3.98"
    ok = licenses.verify_manifest(manifest, root=repo, allowed_sources=("local-build",))
    assert ok["ok"] is True and ok["checked"] == 1
    bad_source = licenses.verify_manifest(manifest, root=repo, allowed_sources=("other",))
    assert bad_source["ok"] is False
    (repo / "scripts" / "a.py").write_text("tampered\n", encoding="utf-8")
    tampered = licenses.verify_manifest(manifest, root=repo)
    assert tampered["ok"] is False and tampered["results"][0]["ok"] is False
    evil = tmp_path / "evil.json"
    evil.write_text(json.dumps({"files": {"../outside.txt": "00"}}), encoding="utf-8")
    esc = licenses.verify_manifest(evil, root=repo)
    assert esc["ok"] is False


def test_recovery_status_reports_backups_stale_jobs_and_cua(tmp_path):
    ws = _ws(tmp_path)
    (ws / "backups" / "20261217-010203").mkdir(parents=True)
    (ws / "backups" / "20261217-010203" / "state.json").write_text("{}", encoding="utf-8")
    (ws / "state" / "application" / "jobs" / "job_run.json").write_text(json.dumps({
        "job_id": "job_run", "status": "running", "updated_at": "2026-12-17T00:00:00Z",
    }), encoding="utf-8")
    (ws / "state" / "cua").mkdir(parents=True)
    (ws / "state" / "cua" / "state.json").write_text(json.dumps({"actions": {
        "a1": {"status": "pending_approval"}, "a2": {"status": "done"},
    }}), encoding="utf-8")
    status = recovery.recovery_status(ws)
    assert status["latest_backup"] == "20261217-010203"
    assert status["running_jobs"] == 1
    assert status["pending_cua_actions"] == 1
    assert status["rollback_plan"]


def test_ops_cli_status_and_verify_release(tmp_path):
    ws = _ws(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "f.txt").write_text("ok\n", encoding="utf-8")
    manifest = licenses.write_manifest(repo, ["f.txt"], tmp_path / "m.json", source="build")
    from partner.ops.cli import main
    assert main(["--workspace", str(ws), "status"]) == 0
    assert main(["verify-release", str(manifest), "--root", str(repo), "--source", "build"]) == 0
    (repo / "f.txt").write_text("bad\n", encoding="utf-8")
    assert main(["verify-release", str(manifest), "--root", str(repo)]) == 1
