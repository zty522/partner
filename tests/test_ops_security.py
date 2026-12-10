"""G11: credentials, confined argv, spill, compaction, telemetry, doctor, startup."""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from partner.ops import credentials, startup
from partner.ops.compaction import DeterministicCompactor, compact_messages
from partner.ops.confined import ConfinedArgv, ConfinedError
from partner.ops.doctor import run_doctor
from partner.ops.spill import bound_output
from partner.ops.telemetry import emit, scan_secrets


def test_credential_refs_never_hold_values(monkeypatch):
    monkeypatch.setenv("DEMO_API_KEY", "sk-super-secret-value-1234567890")
    ref = credentials.CredentialRef.parse("secret://DEMO_API_KEY")
    assert ref.name == "DEMO_API_KEY"
    assert "sk-" not in json.dumps(ref.describe())
    assert credentials.resolve("env:DEMO_API_KEY") == "sk-super-secret-value-1234567890"
    with pytest.raises(credentials.CredentialError):
        credentials.resolve("literal-value")
    with pytest.raises(credentials.CredentialError):
        credentials.resolve("secret://MISSING")
    masked = credentials.redact("key=sk-super-secret-value-1234567890 Bearer abcdef token: xyz987")
    assert "sk-super" not in masked and "Bearer abcdef" not in masked and "xyz987" not in masked
    ok, reason = credentials.assert_clean("safe text")
    assert ok is True and reason == ""


def test_event_log_sanitize_scrubs_free_text_secrets():
    from partner.runtime.event_run_log import sanitize

    value = sanitize({"note": "api_key=abc12345 and sk-abcdefghijklmnopqrstuvwx"})
    assert "abc12345" not in json.dumps(value)
    assert "sk-abcdefghij" not in json.dumps(value)


def test_confined_argv_rejects_shell_and_escape(tmp_path):
    confined = ConfinedArgv(tmp_path)
    with pytest.raises(ConfinedError):
        confined.validate(["sh", "-c", "echo hi"])
    with pytest.raises(ConfinedError):
        confined.validate(["python", "-c", "print(1); rm -rf /"])
    with pytest.raises(ConfinedError):
        confined.validate(["python", str(Path.home() / "outside.py")])
    result = confined.run(["python", "-c", "print('ok')"])
    assert result.returncode == 0 and "ok" in result.stdout


def test_spill_keeps_full_evidence_with_private_file(tmp_path):
    text = "x" * 5000
    result = bound_output(text, max_chars=1000, spill_dir=tmp_path / "spill", name="tool")
    assert result.spilled is True
    assert result.original_chars == 5000 and len(result.text) <= 1000
    path = Path(result.path)
    assert path.is_file() and path.read_text(encoding="utf-8") == text
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    small = bound_output("short", max_chars=1000, spill_dir=tmp_path / "spill")
    assert small.spilled is False


def test_compaction_keeps_recent_messages_within_budget():
    messages = [{"role": "user", "content": "x" * 3000} for _ in range(10)]
    compacted = compact_messages(messages, max_chars=4000)
    assert 1 <= len(compacted) <= 4
    assert all(len(str(row["content"])) <= 1300 for row in compacted)
    assert len(DeterministicCompactor(keep_last=2).compact(messages, max_chars=4000)) == 2


def test_telemetry_redacts_and_scans(tmp_path):
    path = tmp_path / "state" / "telemetry" / "events.jsonl"
    receipt = emit("candidate.apply", {"detail": "token=abc12345", "ok": True},
                   workspace=tmp_path)
    assert receipt["ok"] is True
    row = json.loads(path.read_text(encoding="utf-8").strip())
    assert row["event"] == "candidate.apply"
    assert "abc12345" not in json.dumps(row)
    assert scan_secrets([path]) == []
    path.write_text("api_key=leaked12345\n", encoding="utf-8")
    assert scan_secrets([path])


def test_startup_error_attribution():
    value = startup.explain(ModuleNotFoundError("No module named 'x'"), stage="boot")
    assert value["cause"] == "missing_dependency" and value["retryable"] is True
    perm = startup.explain(PermissionError("denied"), stage="token")
    assert perm["cause"] == "permission"
    import errno

    port = startup.explain(OSError(errno.EADDRINUSE, "in use"), stage="bind")
    assert port["cause"] == "port_in_use"


def test_doctor_reports_healthy_and_invalid_workspace(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "partner_config.json").write_text('{"runtime": {}}', encoding="utf-8")
    token = tmp_path / "state" / "host" / "token"
    token.parent.mkdir(parents=True)
    token.write_text("host_x\n", encoding="utf-8")
    token.chmod(0o600)
    report = run_doctor(tmp_path)
    assert report["ok"] is True
    checks = {row["name"]: row for row in report["checks"]}
    assert checks["host_token_private"]["ok"] is True
    (tmp_path / "config" / "partner_config.json").write_text("{invalid", encoding="utf-8")
    broken = run_doctor(tmp_path)
    assert broken["ok"] is False
    assert broken["next_action"]
