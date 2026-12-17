"""Data base tests: migration, projection, lineage, search, quality, backup, redaction."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _data_eval_fixture import BASE_TS, build_clean_workspace, build_workspace  # noqa: E402

from partner.data_platform.backup import (  # noqa: E402
    BackupCorruptionError,
    create_backup,
    list_backups,
    restore_backup,
    verify_backup,
)
from partner.data_platform.models import DATA_PLATFORM_SCHEMA_VERSION, ENTITY_TYPES  # noqa: E402
from partner.data_platform.service import DataPlatform  # noqa: E402
from partner.data_platform.store import DataPlatformError, DataStore, SchemaVersionError  # noqa: E402

SECRETS = ("alice@example.com", "sk-demo-secret", "13800138000")


@pytest.fixture()
def workspace(tmp_path) -> Path:
    # Full fixture includes two real eval-platform runs (agent_contract v1/v2).
    return build_workspace(tmp_path / "ws")["workspace"]


@pytest.fixture()
def imported(tmp_path, workspace):
    platform = DataPlatform(workspace)
    report = platform.import_workspace()
    return platform, report


def _raw_rows(platform: DataPlatform) -> list[dict]:
    conn = sqlite3.connect(str(platform.store.db_path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM records ORDER BY record_id")]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# migration / schema
# ---------------------------------------------------------------------------


def test_migration_upgrades_v1_to_v2_and_is_idempotent(tmp_path):
    store = DataStore(tmp_path / "mig")
    first = store.migrate(target_version=1)
    assert first == {"from_version": 0, "to_version": 1, "applied": [1]}
    state = store.schema_state()
    assert state["schema_version"] == 1
    assert state["pending_migrations"] == [2]

    # A v1 projection is detected as behind and refused when auto-migrate is off.
    stale = DataStore(tmp_path / "mig", auto_migrate=False)
    with pytest.raises(SchemaVersionError):
        stale.list_records()
    quality = DataPlatform(tmp_path / "mig", auto_migrate=False).quality()
    assert quality["initialized"] is True
    assert "schema_version_mismatch" in quality["issue_counts"]
    assert quality["ok"] is False

    # Upgrade to latest adds FTS + audit logs; re-running is a no-op.
    second = store.migrate()
    assert second["applied"] == [2]
    assert store.schema_state()["schema_version"] == DATA_PLATFORM_SCHEMA_VERSION
    assert store.schema_state()["pending_migrations"] == []
    assert store.migrate()["applied"] == []
    conn = sqlite3.connect(str(store.db_path))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        migrations = [r[0] for r in conn.execute("SELECT version FROM migrations ORDER BY version")]
        fts_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='records_fts'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert {"records", "record_versions", "provenance_refs", "edges", "artifacts",
            "redaction_log", "retention_log", "migrations", "records_fts"} <= tables
    assert migrations == [1, 2]
    assert "trigram" in fts_sql.lower() or "fts5" in fts_sql.lower()
    # Clean empty v2 projection.
    clean = DataPlatform(tmp_path / "mig").quality()
    assert clean["ok"] is True


def test_status_before_and_after_import(tmp_path, workspace):
    platform = DataPlatform(workspace)
    before = platform.status()
    assert before["initialized"] is False
    assert before["counts"]["records"] == 0
    assert before["schema"]["db_path"] == str(platform.store.db_path)

    missing = platform.quality()
    assert missing["ok"] is False
    assert missing["issue_counts"].get("projection_missing") == 1

    report = platform.import_workspace()
    after = platform.status()
    assert after["initialized"] is True
    assert after["schema"]["schema_version"] == DATA_PLATFORM_SCHEMA_VERSION
    # ``created`` counts live rows; ``updated`` rows are the same live records
    # enriched by a second importer (subagent session events -> native record).
    assert after["counts"]["records"] == report["records_created"]
    assert after["last_import"]["batch_id"] == report["batch_id"]
    assert after["fts"]["available"] is True
    assert report["records_created"] > 20
    assert report["edges_added"] > 15
    assert report["artifacts_added"] == 1
    assert report["redacted_fields"] >= 5
    assert report["skipped"] == []


# ---------------------------------------------------------------------------
# projection / provenance / lineage
# ---------------------------------------------------------------------------


def test_import_projects_all_entity_types_with_provenance(imported):
    platform, report = imported
    counts = platform.status()["counts"]
    assert set(counts["by_entity"]) == set(ENTITY_TYPES)
    assert counts["by_entity"]["session"] == 2
    assert counts["by_entity"]["message"] == 4
    assert counts["by_entity"]["tool_call"] == 3
    assert counts["by_entity"]["job"] == 2
    assert counts["by_entity"]["approval"] == 2
    assert counts["by_entity"]["claim"] >= 5
    assert counts["by_entity"]["verdict"] >= 5
    assert counts["provenance"] > counts["records"]
    assert counts["artifacts"] == 1

    # Secrets/PII are scrubbed from every projected payload/version.
    rows = _raw_rows(platform)
    assert rows
    for row in rows:
        blob = (row["payload_json"] or "") + (row["content_text"] or "") + (row["title"] or "")
        for secret in SECRETS:
            assert secret not in blob, f"{row['record_id']} leaked {secret}"
    conn = sqlite3.connect(str(platform.store.db_path))
    try:
        versions = conn.execute("SELECT payload_json, content_text, title FROM record_versions").fetchall()
    finally:
        conn.close()
    for payload_json, text, title in versions:
        blob = (payload_json or "") + (text or "") + (title or "")
        for secret in SECRETS:
            assert secret not in blob

    # Every record has provenance pointing back to an existing source.
    for row in rows:
        record = platform.get_record(row["record_id"])
        assert record["provenance"], row["record_id"]
        for ref in record["provenance"]:
            assert ref["ref"]
            assert ref["sha256"], (row["record_id"], ref["ref"])

    # Source formats round-trip into searchable fields.
    approval = platform.get_record("approval:ap_demo_1")
    assert approval["status"] == "approved"
    assert approval["payload"]["tool"] == "fs_write"
    assert approval["payload"]["arguments"]["content"] == "***" or "***" in json.dumps(approval["payload"])
    job = platform.get_record("job:job_demo_1")
    assert job["payload"]["metadata"]["session_id"] == "sess_demo0001"
    tool_call = platform.get_record("tool_call:call_demo_write")
    assert tool_call["status"] == "ok"
    assert tool_call["payload"]["arguments"]["path"] == "out/summary.md"


def test_import_is_idempotent(imported, tmp_path):
    platform, _report = imported
    before = platform.status()["counts"]
    second = platform.import_workspace()
    assert second["records_created"] == 0
    assert second["records_updated"] == 0
    assert second["records_unchanged"] > 20
    assert second["edges_added"] == 0
    assert second["artifacts_added"] == 0
    assert platform.status()["counts"]["records"] == before["records"]
    assert platform.status()["counts"]["edges"] == before["edges"]


def test_lineage_walks_up_and_down_with_versions_and_provenance(imported):
    platform, _ = imported
    down = platform.lineage("session:sess_demo0001", direction="down", depth=2)
    nodes = {n["record_id"] for n in down["nodes"]}
    assert {"session:sess_demo0001", "message:msg_user_1", "message:msg_assistant_1",
            "tool_call:call_demo_ro", "tool_call:call_demo_write",
            "job:job_demo_1", "approval:ap_demo_1"} <= nodes
    relations = {(e["from"], e["relation"], e["to"]) for e in down["edges"]}
    assert ("message:msg_user_1", "belongs_to", "session:sess_demo0001") in relations
    assert ("tool_call:call_demo_write", "belongs_to", "session:sess_demo0001") in relations
    assert ("approval:ap_demo_1", "approves", "tool_call:call_demo_write") in relations
    assert ("job:job_demo_1", "belongs_to", "session:sess_demo0001") in relations
    assert ("job:job_demo_1", "triggered_by", "message:msg_user_1") in relations
    assert down["dangling_endpoints"] == []
    session_node = next(n for n in down["nodes"] if n["record_id"] == "session:sess_demo0001")
    assert any(ref["ref_type"] == "file" and "sessions/sess_demo0001/session.v1.jsonl" in ref["ref"]
               for ref in session_node["provenance"])
    assert any(ref["ref_type"] == "file" and "header.json" in ref["ref"]
               for ref in session_node["provenance"])

    up = platform.lineage("tool_call:call_demo_write", direction="up", depth=1)
    assert {n["record_id"] for n in up["nodes"]} == {"tool_call:call_demo_write",
                                                     "session:sess_demo0001"}

    # Subagent was projected from session events (v1) then enriched by the native
    # subagent record (v2): both versions and both provenance refs are kept.
    sub = platform.lineage("subagent:sub_demo_1", direction="down", depth=1)
    node = next(n for n in sub["nodes"] if n["record_id"] == "subagent:sub_demo_1")
    assert [v["version"] for v in node["versions"]] == [1, 2]
    refs = " ".join(ref["ref"] for ref in node["provenance"])
    assert "subagents/sub_demo_1.json" in refs
    assert "sessions/sess_demo0002/session.v1.jsonl" in refs
    assert node["status"] == "waiting_parent_approval"

    # Verdict -> claim lineage.
    verdict_lineage = platform.lineage("claim:bet_demo", direction="down", depth=1)
    assert {n["record_id"] for n in verdict_lineage["nodes"]} == {"claim:bet_demo", "verdict:stl_demo"}
    assert verdict_lineage["edges"][0]["relation"] == "belongs_to"
    assert platform.lineage("session:does_not_exist") is None
    with pytest.raises(ValueError):
        platform.lineage("session:sess_demo0001", direction="sideways")


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_is_bounded_indexed_and_respects_redaction(imported):
    platform, _ = imported
    result = platform.search("approval", limit=5)
    assert result["mode"] == "fts"
    assert 0 < result["count"] <= 5
    assert result["total"] >= result["count"]
    assert result["has_more"] is True
    assert all("snippet" in item for item in result["items"])

    jobs_only = platform.search("approval", entity_types=["job"])
    assert {item["entity_type"] for item in jobs_only["items"]} == {"job"}
    assert any(item["record_id"] == "job:job_demo_1" for item in jobs_only["items"])

    # Chinese substring query works through the trigram index.
    zh = platform.search("子任务", limit=10)
    assert any(item["record_id"] == "message:msg_user_2" for item in zh["items"])

    # Short queries (<3 chars) fall back to a bounded LIKE scan.
    short = platform.search("fs", limit=10)
    assert short["mode"] == "like"
    assert short["count"] > 0

    # Payload text is searchable too (e.g. tool arguments/names).
    tool = platform.search("fs_write", limit=10)
    assert any(item["entity_type"] in {"tool_call", "approval"} for item in tool["items"])

    # Redacted secrets/PII are not searchable.
    for secret in ("alice", "sk-demo-secret", "13800138000", "alice@example.com"):
        assert platform.search(secret)["total"] == 0

    # Time filters and pagination are bounded.
    recent = platform.search("approval", since=BASE_TS - 100, until=BASE_TS + 100)
    assert recent["count"] == recent["total"]
    page1 = platform.search("", entity_types=["message"], limit=2, offset=0)
    page2 = platform.search("", entity_types=["message"], limit=2, offset=2)
    assert {i["record_id"] for i in page1["items"]}.isdisjoint({i["record_id"] for i in page2["items"]})
    capped = platform.search("approval", limit=1000)
    assert capped["limit"] == 100

    with pytest.raises(DataPlatformError):
        platform.search("x", entity_types=["not_a_type"])
    with pytest.raises(ValueError):
        platform.search("x", since="not-a-date")


# ---------------------------------------------------------------------------
# quality checks
# ---------------------------------------------------------------------------


def test_quality_clean_after_import_and_detects_retention(imported):
    platform, _ = imported
    report = platform.quality(strict=True)
    assert report["initialized"] is True
    assert report["ok"] is True
    assert report["strict_ok"] is True
    assert report["issues"] == []
    assert report["counts"]["records"] > 20
    codes = {check["code"]: check for check in report["checks"]}
    assert codes["orphan_edge"]["ok"] is True
    assert codes["dangling_artifact"]["ok"] is True
    assert codes["unredacted_sensitive_data"]["ok"] is True

    # Retention expiry with a zero-day policy is reported as a warning.
    expired = platform.quality(retention_policy={"tool_call": 0})
    assert expired["issue_counts"].get("retention_expired") == 3
    assert expired["ok"] is True  # warnings only
    assert expired["strict_ok"] is False
    strict = platform.quality(retention_policy={"tool_call": 0}, strict=True)
    assert strict["ok"] is False


def test_quality_detects_injected_issues(imported):
    platform, _ = imported
    db = platform.store.db_path
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        source_message = conn.execute(
            "SELECT * FROM records WHERE record_id='message:msg_user_1'"
        ).fetchone()
        # 1) orphan edge (target missing) + 2) dangling artifact + checksum mismatch
        conn.execute(
            "INSERT INTO edges(from_record_id, to_record_id, relation, created_at) VALUES (?,?,?,?)",
            ("session:sess_demo0001", "message:msg_ghost", "belongs_to", BASE_TS),
        )
        conn.execute(
            "INSERT INTO artifacts(artifact_id, path, relative_path, byte_size, sha256, created_at, imported_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("artifact_ghost", "/tmp/definitely-missing-artifact-file.txt", "", 1, "0" * 64,
             BASE_TS, BASE_TS),
        )
        # 3) dangling artifact with mismatched checksum
        conn.execute(
            "INSERT INTO artifacts(artifact_id, path, relative_path, byte_size, sha256, created_at, imported_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("artifact_bad_sha", str(platform.workspace / "artifacts" / "demo_report.json"),
             "artifacts/demo_report.json", 1, "1" * 64, BASE_TS, BASE_TS),
        )
        # 4) record with missing provenance and invalid payload + sensitive content
        conn.execute(
            "INSERT INTO records(record_id, entity_type, canonical_id, source_system, title, "
            "content_text, created_at, updated_at, imported_at, version, sha256, payload_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("message:msg_bad", "message", "msg_bad", "test", "leaked contact",
             "email alice@example.com", BASE_TS, BASE_TS, BASE_TS, 1, "badsha",
             json.dumps({"message_id": "msg_bad", "role": "user",
                         "session_id": "sess_missing", "text": "alice@example.com"})),
        )
        # 5) invalid JSON payload record (schema violation + provenance ok)
        conn.execute(
            "INSERT INTO records(record_id, entity_type, canonical_id, source_system, created_at, "
            "updated_at, imported_at, version, sha256, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("job:job_broken", "job", "job_broken", "test", BASE_TS, BASE_TS, BASE_TS, 1,
             "broken", "{not json"),
        )
        conn.execute(
            "INSERT INTO provenance_refs(record_id, ref_type, ref, sha256, created_at) VALUES (?,?,?,?,?)",
            ("job:job_broken", "source", "test:job_broken", "", BASE_TS),
        )
        # 6) duplicate message content in the same session scope (with provenance)
        conn.execute(
            "INSERT INTO records(record_id, entity_type, canonical_id, source_system, title, "
            "content_text, created_at, updated_at, imported_at, version, sha256, payload_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("message:msg_dup", "message", "msg_dup", "test", source_message["title"],
             source_message["content_text"], BASE_TS, BASE_TS, BASE_TS, 1,
             source_message["sha256"], source_message["payload_json"]),
        )
        conn.execute(
            "INSERT INTO provenance_refs(record_id, ref_type, ref, sha256, created_at) VALUES (?,?,?,?,?)",
            ("message:msg_dup", "source", "test:msg_dup", "", BASE_TS),
        )
        # 7) provenance target missing
        conn.execute(
            "DELETE FROM provenance_refs WHERE record_id='approval:ap_demo_2'"
        )
        conn.execute(
            "INSERT INTO provenance_refs(record_id, ref_type, ref, sha256, version, detail_json, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("approval:ap_demo_2", "file", "state/web/approvals.json#missing",
             "0" * 64, "1", json.dumps({"path": "/tmp/no-such-approval-source.json"}), BASE_TS),
        )
        conn.commit()
    finally:
        conn.close()

    report = platform.quality()
    codes = report["issue_counts"]
    assert report["ok"] is False
    for code in (
        "orphan_edge", "orphan_record", "missing_provenance", "invalid_payload",
        "schema_violation", "duplicate_record", "dangling_artifact",
        "artifact_checksum_mismatch", "missing_ref", "unredacted_sensitive_data",
    ):
        assert codes.get(code, 0) >= 1, f"expected {code}, got {sorted(codes)}"
    assert report["severity_counts"]["critical"] >= 1
    sensitive = [i for i in report["issues"] if i["code"] == "unredacted_sensitive_data"]
    assert any("pii_email" in i.get("rules", []) for i in sensitive)
    # Never echo the raw secret in the quality report.
    assert "alice@example.com" not in json.dumps(report)
    # Orphan edge details name both endpoints.
    orphan = next(i for i in report["issues"] if i["code"] == "orphan_edge")
    assert orphan["to_record"] == "message:msg_ghost"


# ---------------------------------------------------------------------------
# redaction / scrubbing
# ---------------------------------------------------------------------------


def test_raw_import_is_flagged_and_scrub_cleans_projection(tmp_path):
    ws = build_clean_workspace(tmp_path / "raw")
    platform = DataPlatform(ws)
    report = platform.import_workspace(redact=False)
    assert report["redacted_fields"] == 0
    raw_quality = platform.quality()
    assert raw_quality["ok"] is False
    assert raw_quality["issue_counts"].get("unredacted_sensitive_data", 0) >= 5
    assert raw_quality["severity_counts"]["critical"] >= 5
    assert any(r for r in _raw_rows(platform) if "alice@example.com" in (r["payload_json"] or ""))

    dry = platform.redact(dry_run=True)
    assert dry["redacted_count"] >= 5
    assert dry["dry_run"] is True
    # Dry-run does not change the projection.
    assert raw_quality["issue_counts"]["unredacted_sensitive_data"] == platform.quality()["issue_counts"]["unredacted_sensitive_data"]

    scrub = platform.redact()
    assert scrub["redacted_count"] == dry["redacted_count"]
    assert scrub["dry_run"] is False
    after = platform.quality()
    assert after["ok"] is True
    assert after["issue_counts"].get("unredacted_sensitive_data", 0) == 0
    scrubbed_ids = {item["record_id"] for item in dry["records"]}
    assert len(scrubbed_ids) == dry["redacted_count"]
    for row in _raw_rows(platform):
        blob = (row["payload_json"] or "") + (row["content_text"] or "") + (row["title"] or "")
        for secret in SECRETS:
            assert secret not in blob
        if row["record_id"] in scrubbed_ids:
            assert row["redacted"] == 1
    # Redaction is idempotent and audited (hashes/rules only, never the value).
    assert platform.redact()["redacted_count"] == 0
    conn = sqlite3.connect(str(platform.store.db_path))
    try:
        log = [dict(zip(("mode", "target", "rule", "before_sha256", "after_sha256", "dry_run"),
                        row)) for row in conn.execute(
            "SELECT mode, target, rule, before_sha256, after_sha256, dry_run FROM redaction_log ORDER BY log_id"
        )]
    finally:
        conn.close()
    assert len(log) >= dry["redacted_count"] + scrub["redacted_count"]
    assert any(entry["mode"] == "scrub" and entry["dry_run"] == 0 for entry in log)
    assert all(secret not in json.dumps(entry) for entry in log for secret in SECRETS)


# ---------------------------------------------------------------------------
# export / import roundtrip
# ---------------------------------------------------------------------------


def test_export_redaction_and_import_roundtrip(imported, tmp_path):
    platform, _ = imported
    jsonl_text = platform.export(fmt="jsonl")
    bundle = platform.export(fmt="json")
    assert bundle["format"] == "partner.data_platform.export/v1"
    assert bundle["redaction"] == "applied"
    assert bundle["counts"]["records"] == platform.status()["counts"]["records"]
    assert bundle["counts"]["edges"] == platform.status()["counts"]["edges"]
    assert bundle["bundle_sha256"]
    serialized = json.dumps(bundle, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in serialized
    assert "***" in serialized
    for line in jsonl_text.splitlines():
        assert all(secret not in line for secret in SECRETS)

    # JSONL roundtrip into a brand-new workspace.
    export_path = tmp_path / "export.jsonl"
    export_path.write_text(jsonl_text, encoding="utf-8")
    target = DataPlatform(tmp_path / "restored_ws")
    result = target.import_file(export_path)
    assert result["records_created"] == bundle["counts"]["records"]
    assert result["edges_added"] == bundle["counts"]["edges"]
    assert result["artifacts_added"] == bundle["counts"]["artifacts"]
    assert target.status()["counts"]["by_entity"] == platform.status()["counts"]["by_entity"]
    assert target.quality()["ok"] is True
    assert target.lineage("tool_call:call_demo_write", direction="up")["dangling_endpoints"] == []
    # Roundtrip preserves versions (subagent v1/v2) and lineage.
    sub = target.lineage("subagent:sub_demo_1", direction="down")
    node = next(n for n in sub["nodes"] if n["record_id"] == "subagent:sub_demo_1")
    assert [v["version"] for v in node["versions"]] == [1, 2]

    # Tampered bundle checksum fails closed.
    tampered = tmp_path / "tampered.json"
    bad = dict(bundle)
    bad["records"] = [dict(r) for r in bundle["records"]]
    bad["records"][0] = {**bad["records"][0], "title": "tampered"}
    tampered.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="bundle_sha256"):
        DataPlatform(tmp_path / "tampered_ws").import_file(tampered)


def test_export_redacts_raw_projection_and_import_redacts_raw_bundle(tmp_path):
    ws = build_clean_workspace(tmp_path / "raw")
    platform = DataPlatform(ws)
    platform.import_workspace(redact=False)
    raw_bundle = platform.export(fmt="json", redact=False)
    raw_serialized = json.dumps(raw_bundle, ensure_ascii=False)
    assert any(secret in raw_serialized for secret in SECRETS)

    redacted_bundle = platform.export(fmt="json", redact=True)
    redacted_serialized = json.dumps(redacted_bundle, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in redacted_serialized
    # Versions section is scrubbed as well as current records.
    for version_row in redacted_bundle["versions"]:
        blob = json.dumps(version_row, ensure_ascii=False)
        for secret in SECRETS:
            assert secret not in blob

    # Importing the raw bundle with default redaction scrubs on the way in.
    redacted_target = DataPlatform(tmp_path / "from_raw")
    result = redacted_target.import_file(
        _write_json(tmp_path / "raw_bundle.json", raw_bundle), redact=True
    )
    assert result["records_created"] > 20
    assert redacted_target.quality()["ok"] is True
    for row in _raw_rows(redacted_target):
        blob = (row["payload_json"] or "") + (row["content_text"] or "") + (row["title"] or "")
        for secret in SECRETS:
            assert secret not in blob


def _write_json(path: Path, value) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# backup / restore
# ---------------------------------------------------------------------------


def test_backup_restore_roundtrip_and_checksums(imported, tmp_path):
    platform, _ = imported
    manifest = platform.backup(label="test-backup")
    backup_dir = Path(manifest["backup_dir"])
    assert backup_dir.is_dir()
    assert manifest["format"] == "partner.data_platform.backup/v1"
    assert manifest["label"] == "test-backup"
    assert {entry["path"] for entry in manifest["files"]} >= {
        "data_platform.db", "export.jsonl", "artifacts/artifact_demo_1/demo_report.json",
    }
    assert manifest["db"]["integrity"] == ["ok"]
    assert manifest["db"]["counts"]["records"] == platform.status()["counts"]["records"]
    assert manifest["artifacts"][0]["workspace_path"] == "artifacts/demo_report.json"

    verification = verify_backup(backup_dir)
    assert verification["ok"] is True
    assert verification["problems"] == []

    # Restore into a clean workspace: counts, artifact and record content match.
    target_ws = tmp_path / "restored"
    report = restore_backup(backup_dir, target_ws)
    assert report["ok"] is True
    assert report["restored"] is True
    assert report["post_restore"]["counts_match_manifest"] is True
    assert report["post_restore"]["integrity_check"] == ["ok"]
    assert report["counts"]["records"] == platform.status()["counts"]["records"]
    assert (target_ws / "artifacts" / "demo_report.json").is_file()
    restored = DataPlatform(target_ws)
    assert restored.quality()["ok"] is True
    assert restored.search("approval", limit=3)["count"] > 0
    assert restored.get_record("job:job_demo_1")["payload"]["metadata"]["session_id"] == "sess_demo0001"
    assert restored.lineage("session:sess_demo0001", direction="down")["dangling_endpoints"] == []

    # verify_only does not write the target.
    verify_only = restore_backup(backup_dir, tmp_path / "verify_only_ws", verify_only=True)
    assert verify_only["verified"] is True
    assert verify_only["restored"] is False
    assert not (tmp_path / "verify_only_ws" / "state" / "data_platform" / "data_platform.db").exists()

    listed = list_backups(platform.workspace)
    assert any(item["backup_id"] == manifest["backup_id"] for item in listed)


def test_backup_corruption_detection_fails_closed(imported, tmp_path):
    platform, _ = imported
    manifest = platform.backup(label="corruption")
    good = Path(manifest["backup_dir"])
    assert verify_backup(good)["ok"] is True

    # 1) tampered snapshot bytes
    tampered_db = tmp_path / "tampered_db"
    import shutil

    shutil.copytree(good, tampered_db)
    with (tampered_db / "data_platform.db").open("ab") as handle:
        handle.write(b"CORRUPTION")
    verify = verify_backup(tampered_db)
    assert verify["ok"] is False
    assert any("checksum mismatch" in p and "data_platform.db" in p for p in verify["problems"])
    target_ws = tmp_path / "should_not_exist"
    with pytest.raises(BackupCorruptionError):
        restore_backup(tampered_db, target_ws)
    assert not (target_ws / "state" / "data_platform" / "data_platform.db").exists()

    # 2) tampered export JSONL
    tampered_export = tmp_path / "tampered_export"
    shutil.copytree(good, tampered_export)
    with (tampered_export / "export.jsonl").open("a", encoding="utf-8") as handle:
        handle.write('{"kind":"manifest","data":{}}\n')
    verify = verify_backup(tampered_export)
    assert verify["ok"] is False
    assert any("export.jsonl" in p for p in verify["problems"])
    with pytest.raises(BackupCorruptionError):
        restore_backup(tampered_export, tmp_path / "should_not_exist_2")

    # 3) missing file
    missing_file = tmp_path / "missing_file"
    shutil.copytree(good, missing_file)
    (missing_file / "antifacts_placeholder").unlink(missing_ok=True)
    (missing_file / "artifacts" / "artifact_demo_1" / "demo_report.json").unlink()
    verify = verify_backup(missing_file)
    assert verify["ok"] is False
    assert any("missing" in p for p in verify["problems"])

    # 4) manifest missing / garbage
    empty = tmp_path / "empty_backup"
    empty.mkdir()
    assert verify_backup(empty)["ok"] is False
    (empty / "manifest.json").write_text("{not json", encoding="utf-8")
    assert verify_backup(empty)["ok"] is False
    with pytest.raises(BackupCorruptionError):
        restore_backup(empty, tmp_path / "should_not_exist_3")


def test_backup_scrubs_raw_projection_and_restores_clean(tmp_path):
    ws = build_clean_workspace(tmp_path / "raw")
    platform = DataPlatform(ws)
    platform.import_workspace(redact=False)
    assert platform.quality()["ok"] is False

    manifest = platform.backup(label="raw")
    backup_dir = Path(manifest["backup_dir"])
    assert manifest["redaction"] == "applied"
    assert manifest["redaction_scrubbed_records"] >= 5
    export_text = (backup_dir / "export.jsonl").read_text(encoding="utf-8")
    for secret in SECRETS:
        assert secret not in export_text
    conn = sqlite3.connect(str(backup_dir / "data_platform.db"))
    try:
        rows = conn.execute("SELECT payload_json, content_text, title FROM records").fetchall()
        vers = conn.execute("SELECT payload_json, content_text, title FROM record_versions").fetchall()
    finally:
        conn.close()
    for row in [*rows, *vers]:
        blob = " ".join(str(part or "") for part in row)
        for secret in SECRETS:
            assert secret not in blob
    # The live projection is untouched by the backup scrub.
    assert any("alice@example.com" in (r["payload_json"] or "") for r in _raw_rows(platform))

    # Restored projection is clean and searchable.
    report = restore_backup(backup_dir, tmp_path / "restored_raw")
    assert report["ok"] is True
    restored = DataPlatform(tmp_path / "restored_raw")
    assert restored.quality()["ok"] is True
    assert restored.search("alice")["total"] == 0


# ---------------------------------------------------------------------------
# retention / delete / CLI
# ---------------------------------------------------------------------------


def test_retention_and_explicit_delete_cascade(imported):
    platform, _ = imported
    before = platform.status()["counts"]
    dry = platform.retention({"tool_call": 0, "approval": 0}, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["selected_count"] == 5
    assert dry["by_entity"] == {"tool_call": 3, "approval": 2}
    assert platform.status()["counts"]["records"] == before["records"]

    applied = platform.retention({"tool_call": 0, "approval": 0})
    assert applied["dry_run"] is False
    assert applied["deleted"]["records"] == 5
    assert applied["deleted"]["edges"] >= 6
    after = platform.status()["counts"]
    assert after["records"] == before["records"] - 5
    assert "tool_call" not in after["by_entity"] and "approval" not in after["by_entity"]
    quality = platform.quality()
    assert quality["ok"] is True
    assert quality["issues"] == []
    # Deleted records are removed from lineage and search.
    assert platform.lineage("session:sess_demo0001", direction="down")["nodes"]
    assert platform.search("fs_write", entity_types=["tool_call", "approval"])["total"] == 0
    conn = sqlite3.connect(str(platform.store.db_path))
    try:
        log = conn.execute("SELECT COUNT(*) FROM retention_log").fetchone()[0]
    finally:
        conn.close()
    assert log == 2

    # Explicit delete removes the record and its incident edges/provenance.
    result = platform.delete(["message:msg_user_1"], reason="test")
    assert result["deleted"]["records"] == 1
    assert platform.get_record("message:msg_user_1") is None
    assert platform.lineage("session:sess_demo0001", direction="down")["dangling_endpoints"] == []
    # Re-import recreates the deleted record from canonical stores.
    again = platform.import_workspace()
    assert again["records_created"] >= 1
    assert platform.get_record("message:msg_user_1") is not None


def test_cli_status_import_quality_backup_restore(tmp_path, capsys):
    from partner.data_platform.__main__ import main as data_main

    ws = build_clean_workspace(tmp_path / "cli_ws")
    assert data_main(["-w", str(ws), "status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["initialized"] is False

    assert data_main(["-w", str(ws), "import", "--json"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["records_created"] > 20

    assert data_main(["-w", str(ws), "quality", "--json"]) == 0
    quality = json.loads(capsys.readouterr().out)
    assert quality["ok"] is True

    assert data_main(["-w", str(ws), "search", "approval", "--limit", "2", "--json"]) == 0
    search = json.loads(capsys.readouterr().out)
    assert search["count"] == 2

    assert data_main(["-w", str(ws), "lineage", "-r", "session:sess_demo0001", "--json"]) == 0
    lineage = json.loads(capsys.readouterr().out)
    assert lineage["root"] == "session:sess_demo0001"

    assert data_main(["-w", str(ws), "backup", "--label", "cli", "--json"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    backup_dir = manifest["backup_dir"]

    assert data_main(["-w", str(ws), "verify-backup", "--backup", backup_dir, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    target = tmp_path / "cli_restored"
    assert data_main(["-w", str(target), "restore", "--backup", backup_dir, "--json"]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["ok"] is True
    assert restored["counts"]["records"] == manifest["counts"]["records"]

    # Corrupted backup -> verify/restore exit code 3.
    tampered = tmp_path / "cli_tampered"
    import shutil

    shutil.copytree(backup_dir, tampered)
    (tampered / "export.jsonl").write_text("tampered", encoding="utf-8")
    assert data_main(["-w", str(ws), "verify-backup", "--backup", str(tampered), "--json"]) == 3
    capsys.readouterr()
    assert data_main(["-w", str(ws), "restore", "--backup", str(tampered), "--json"]) == 3
    capsys.readouterr()

    # Unknown record and quality failure exit codes.
    assert data_main(["-w", str(ws), "lineage", "-r", "session:nope", "--json"]) == 2
    capsys.readouterr()
    assert data_main(["-w", str(ws), "retention", "--days", "0", "--json"]) == 0
    capsys.readouterr()
    assert data_main(["-w", str(ws), "quality", "--strict", "--json"]) == 1
    capsys.readouterr()
