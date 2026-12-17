"""Data quality checks for the data base projection.

Checks are deterministic, read-only and bounded.  Each issue carries a stable
``code``, a ``severity`` and the affected record/edge ids so the CLI/API and
tests can assert on exact categories:

``projection_missing``, ``schema_version_mismatch``, ``migration_gap``,
``migration_checksum_mismatch``, ``invalid_payload``, ``schema_violation``,
``missing_provenance``, ``duplicate_record``, ``orphan_edge``,
``orphan_record``, ``missing_ref``, ``provenance_stale``,
``dangling_artifact``, ``artifact_checksum_mismatch``, ``orphan_artifact``,
``unredacted_sensitive_data``, ``retention_expired``.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence

from .models import (
    DATA_PLATFORM_SCHEMA_VERSION,
    DEFAULT_RETENTION_DAYS,
    ENTITY_REQUIRED_FIELDS,
    ENTITY_TYPES,
    iso_from_epoch,
    now_iso,
    now_ts,
)
from .redaction import scan_text, scan_value
from .store import MIGRATIONS, DataPlatformError, DataStore

MAX_ISSUES_LISTED = 500
MAX_ARTIFACT_SCAN = 5000
MAX_PROVENANCE_SCAN = 50000
MAX_HASH_BYTES = 256 * 1024 * 1024


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                size += len(chunk)
                if size > MAX_HASH_BYTES:
                    return ""
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _issue(
    issues: list[dict[str, Any]],
    counts: dict[str, int],
    code: str,
    severity: str,
    message: str,
    **extra: Any,
) -> None:
    counts[code] = counts.get(code, 0) + 1
    if len(issues) < MAX_ISSUES_LISTED:
        item = {"code": code, "severity": severity, "message": message}
        item.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        issues.append(item)


def _normalise_policy(policy: Mapping[str, int | None] | None) -> dict[str, int | None]:
    if policy is None:
        return dict(DEFAULT_RETENTION_DAYS)
    out: dict[str, int | None] = {}
    for key, value in policy.items():
        if key not in ENTITY_TYPES:
            raise DataPlatformError(f"unknown entity_type in retention policy: {key!r}")
        if value is not None and int(value) < 0:
            raise DataPlatformError(f"retention days must be >= 0: {key}")
        out[key] = None if value is None else int(value)
    return out


def run_quality(
    store: DataStore,
    *,
    retention_policy: Mapping[str, int | None] | None = None,
    check_file_hashes: bool = True,
    now: float | None = None,
) -> dict[str, Any]:
    """Run all quality checks against the projection (read-only)."""
    now = now if now is not None else now_ts()
    policy = _normalise_policy(retention_policy)
    issues: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    base: dict[str, Any] = {
        "generated_at": now_iso(),
        "ok": False,
        "initialized": False,
        "strict_ok": False,
        "db_path": str(store.db_path),
        "expected_schema_version": DATA_PLATFORM_SCHEMA_VERSION,
        "schema_version": 0,
        "counts": {},
        "severity_counts": {"critical": 0, "error": 0, "warning": 0, "info": 0},
        "issue_counts": counts,
        "checks": [],
        "issues": issues,
        "issues_truncated": False,
    }
    if not store.db_path.exists():
        _issue(issues, counts, "projection_missing", "error",
               "projection database does not exist; run import first")
        base["issues_truncated"] = False
        base["checks"] = [{"code": "projection_missing", "ok": False, "count": 1, "severity": "error"}]
        return _finish(base)

    conn = sqlite3.connect(str(store.db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        base["initialized"] = "records" in tables
        if "records" not in tables:
            _issue(issues, counts, "projection_missing", "error",
                   "projection schema is absent (no records table)")
            base["checks"] = [{"code": "projection_missing", "ok": False, "count": 1, "severity": "error"}]
            return _finish(base)
        base["schema_version"] = int(
            (conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
             or {"value": 0})["value"]
        )

        # 1) schema version / migration integrity -------------------------
        version = base["schema_version"]
        if version != DATA_PLATFORM_SCHEMA_VERSION:
            _issue(issues, counts, "schema_version_mismatch", "error",
                   f"projection schema v{version} != expected v{DATA_PLATFORM_SCHEMA_VERSION}",
                   actual=version, expected=DATA_PLATFORM_SCHEMA_VERSION)
        if "migrations" in tables:
            applied = {int(r["version"]): r for r in conn.execute("SELECT * FROM migrations")}
            for ver in sorted(MIGRATIONS):
                if ver <= DATA_PLATFORM_SCHEMA_VERSION and ver not in applied:
                    _issue(issues, counts, "migration_gap", "error",
                           f"migration {ver} is not recorded in migrations table", version=ver)
                    continue
                name, fn = MIGRATIONS[ver]
                from .store import _migration_checksum

                expected_checksum = _migration_checksum(fn)
                if ver in applied and applied[ver]["checksum"] != expected_checksum:
                    _issue(issues, counts, "migration_checksum_mismatch", "error",
                           f"migration {ver} checksum differs from code", version=ver)

        # Load all live records once (bounded by projection size).
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM records WHERE deleted_at IS NULL ORDER BY record_id"
        )]
        by_type: dict[str, dict[str, dict[str, Any]]] = {t: {} for t in ENTITY_TYPES}
        record_ids: set[str] = set()
        payloads: dict[str, dict[str, Any]] = {}
        for row in rows:
            record_ids.add(row["record_id"])
            if row["entity_type"] in by_type:
                by_type[row["entity_type"]][row["canonical_id"]] = row
            try:
                payload = json.loads(row["payload_json"] or "{}")
                if not isinstance(payload, dict):
                    payload = {}
                    _issue(issues, counts, "invalid_payload", "error",
                           "payload is not a JSON object", record_id=row["record_id"])
            except json.JSONDecodeError as exc:
                payload = {}
                _issue(issues, counts, "invalid_payload", "error",
                       f"payload JSON is invalid: {exc}", record_id=row["record_id"])
            payloads[row["record_id"]] = payload
            for field in ENTITY_REQUIRED_FIELDS.get(row["entity_type"], ()):
                if payload.get(field) in (None, ""):
                    _issue(issues, counts, "schema_violation", "error",
                           f"payload missing required field {field!r}",
                           record_id=row["record_id"], field=field)

        # 2) provenance presence ------------------------------------------
        prov_counts: dict[str, int] = {}
        prov_rows: list[dict[str, Any]] = []
        if "provenance_refs" in tables:
            prov_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM provenance_refs ORDER BY ref_id LIMIT ?", (MAX_PROVENANCE_SCAN,)
            )]
            for ref in prov_rows:
                prov_counts[ref["record_id"]] = prov_counts.get(ref["record_id"], 0) + 1
        for row in rows:
            if not prov_counts.get(row["record_id"]):
                _issue(issues, counts, "missing_provenance", "error",
                       "record has no provenance reference", record_id=row["record_id"])

        # 3) orphan edges --------------------------------------------------
        if "edges" in tables:
            for edge in conn.execute("SELECT * FROM edges ORDER BY edge_id"):
                src, dst = edge["from_record_id"], edge["to_record_id"]
                missing = [rid for rid in (src, dst) if rid not in record_ids]
                if missing:
                    _issue(issues, counts, "orphan_edge", "error",
                           f"edge {edge['relation']} references missing record(s)",
                           edge_id=int(edge["edge_id"]), from_record=src, to_record=dst,
                           missing=missing)

        # 4) orphan records (missing parent references) -------------------
        def _parent_check(row: dict[str, Any], code: str, parent_id: str,
                          parent_type: str, severity: str = "error") -> None:
            if not parent_id:
                return
            if parent_id not in by_type[parent_type]:
                _issue(issues, counts, code, severity,
                       f"{row['entity_type']} references missing {parent_type} {parent_id}",
                       record_id=row["record_id"], parent_type=parent_type,
                       parent_id=parent_id)

        for row in rows:
            payload = payloads.get(row["record_id"], {})
            etype = row["entity_type"]
            if etype == "message":
                _parent_check(row, "orphan_record", str(payload.get("session_id") or ""), "session")
            elif etype == "tool_call":
                _parent_check(row, "orphan_record", str(payload.get("session_id") or ""), "session")
            elif etype == "subagent":
                _parent_check(row, "orphan_record", str(payload.get("parent_session_id") or ""),
                              "session", severity="warning")
            elif etype == "approval":
                _parent_check(row, "orphan_record", str(payload.get("session_id") or ""),
                              "session", severity="warning")
                call_id = str(payload.get("call_id") or "")
                if call_id and call_id not in by_type["tool_call"]:
                    # Session-less approval fixtures are allowed; only flag when a
                    # session was linked (meaning the tool call should be present).
                    if payload.get("session_id"):
                        _issue(issues, counts, "orphan_record", "warning",
                               f"approval references missing tool_call {call_id}",
                               record_id=row["record_id"], parent_type="tool_call",
                               parent_id=call_id)
            elif etype == "verdict":
                _parent_check(row, "orphan_record", str(payload.get("claim_id") or ""), "claim")
            elif etype == "job":
                meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                session_id = str(meta.get("session_id") or "")
                if session_id:
                    _parent_check(row, "orphan_record", session_id, "session", severity="warning")
                message_id = str(payload.get("message_id") or "")
                if message_id:
                    _parent_check(row, "orphan_record", message_id, "message", severity="warning")

        # 5) duplicate records (same content in the same parent scope) ----
        dup_groups: dict[tuple[str, str, str], list[str]] = {}
        for row in rows:
            payload = payloads.get(row["record_id"], {})
            scope = str(
                payload.get("session_id") or payload.get("parent_session_id")
                or payload.get("job_id") or payload.get("claim_id") or payload.get("turn_id") or ""
            )
            key = (row["entity_type"], scope, row["sha256"])
            dup_groups.setdefault(key, []).append(row["record_id"])
        for (etype, scope, _sha), ids in sorted(dup_groups.items()):
            if len(ids) > 1 and etype in {"message", "tool_call", "approval", "claim", "verdict", "eval_result"}:
                _issue(issues, counts, "duplicate_record", "warning",
                       f"{len(ids)} {etype} records share identical content in scope {scope or '-'}",
                       entity_type=etype, record_ids=ids[:20])

        # 6) provenance refs: missing files / stale hashes -----------------
        sha_cache: dict[str, str] = {}

        def _cached_sha(path: Path) -> str:
            key = str(path)
            if key not in sha_cache:
                sha_cache[key] = _file_sha256(path)
            return sha_cache[key]

        scanned_refs = 0
        for ref in prov_rows:
            if ref["ref_type"] not in {"file", "sqlite"}:
                continue
            scanned_refs += 1
            try:
                detail = json.loads(ref["detail_json"] or "{}")
            except json.JSONDecodeError:
                detail = {}
            raw_path = detail.get("path") if isinstance(detail, dict) else None
            if not raw_path:
                continue
            path = Path(str(raw_path)).expanduser()
            if not path.exists():
                _issue(issues, counts, "missing_ref", "error",
                       f"provenance target does not exist: {raw_path}",
                       record_id=ref["record_id"], ref=ref["ref"], path=str(path))
                continue
            if check_file_hashes and path.is_file() and scanned_refs <= 5000:
                # File refs store the file sha; sqlite refs store the row sha in
                # ``sha256`` and the database file sha in ``detail.db_sha256``.
                expected = (
                    ref["sha256"] if ref["ref_type"] == "file"
                    else (detail.get("db_sha256") if isinstance(detail, dict) else "")
                )
                actual = _cached_sha(path)
                if expected and actual and actual != expected:
                    _issue(issues, counts, "provenance_stale", "warning",
                           "source file changed since import (append-only drift)",
                           record_id=ref["record_id"], ref=ref["ref"], path=str(path))

        # 7) artifacts: dangling / checksum / orphan ----------------------
        if "artifacts" in tables:
            artifacts = [dict(r) for r in conn.execute(
                "SELECT * FROM artifacts ORDER BY artifact_id LIMIT ?", (MAX_ARTIFACT_SCAN,)
            )]
            if len(artifacts) >= MAX_ARTIFACT_SCAN:
                _issue(issues, counts, "artifact_scan_truncated", "info",
                       f"artifact scan truncated at {MAX_ARTIFACT_SCAN}")
            for art in artifacts:
                resolved = store._resolve_artifact_path(art["path"], art["relative_path"] or "")
                if art["record_id"] and art["record_id"] not in record_ids:
                    _issue(issues, counts, "orphan_artifact", "warning",
                           "artifact references missing record", artifact_id=art["artifact_id"],
                           record_id=art["record_id"])
                if art["job_id"] and art["job_id"] not in by_type["job"]:
                    _issue(issues, counts, "orphan_artifact", "warning",
                           f"artifact references missing job {art['job_id']}",
                           artifact_id=art["artifact_id"], job_id=art["job_id"])
                if not resolved.exists() or not resolved.is_file():
                    _issue(issues, counts, "dangling_artifact", "error",
                           "artifact file is missing on disk", artifact_id=art["artifact_id"],
                           path=art["path"])
                    continue
                if check_file_hashes and art["sha256"]:
                    actual = _cached_sha(resolved)
                    if actual and actual != art["sha256"]:
                        _issue(issues, counts, "artifact_checksum_mismatch", "error",
                               "artifact sha256 differs from registered value",
                               artifact_id=art["artifact_id"], path=art["path"],
                               expected=art["sha256"], actual=actual)

        # 8) unredacted sensitive data ------------------------------------
        for row in rows:
            payload = payloads.get(row["record_id"], {})
            hits = scan_value(payload)
            hits += [("content_text", f.rule) for f in scan_text(row["content_text"])]
            hits += [("title", f.rule) for f in scan_text(row["title"])]
            if hits:
                _issue(issues, counts, "unredacted_sensitive_data", "critical",
                       "record still contains secret/PII-like content",
                       record_id=row["record_id"],
                       rules=sorted({rule for _p, rule in hits})[:10],
                       fields=sorted({path for path, _rule in hits})[:10])

        # 9) retention expiry ---------------------------------------------
        for row in rows:
            days = policy.get(row["entity_type"])
            if days is None:
                continue
            cutoff = now - float(days) * 86400.0
            created = row["created_at"] if row["created_at"] is not None else row["imported_at"]
            if created is not None and float(created) < cutoff:
                _issue(issues, counts, "retention_expired", "warning",
                       f"{row['entity_type']} record is older than the {days}-day retention window",
                       record_id=row["record_id"], entity_type=row["entity_type"],
                       created_at=iso_from_epoch(float(created)))

        base["counts"] = {
            "records": len(rows),
            "edges": int(conn.execute("SELECT COUNT(*) AS n FROM edges").fetchone()["n"])
            if "edges" in tables else 0,
            "provenance": len(prov_rows),
            "artifacts": int(conn.execute("SELECT COUNT(*) AS n FROM artifacts").fetchone()["n"])
            if "artifacts" in tables else 0,
            "by_entity": {
                etype: len(bucket) for etype, bucket in by_type.items() if bucket
            },
        }
    finally:
        conn.close()
    check_codes: set[str] = set()
    base["checks"] = [
        {"code": code, "ok": counts.get(code, 0) == 0, "count": counts.get(code, 0),
         "severity": _severity_of(code)}
        for code in _CHECK_ORDER
    ]
    del check_codes
    return _finish(base)


_CHECK_ORDER = (
    "projection_missing",
    "schema_version_mismatch",
    "migration_gap",
    "migration_checksum_mismatch",
    "invalid_payload",
    "schema_violation",
    "missing_provenance",
    "orphan_edge",
    "orphan_record",
    "missing_ref",
    "provenance_stale",
    "dangling_artifact",
    "artifact_checksum_mismatch",
    "orphan_artifact",
    "duplicate_record",
    "unredacted_sensitive_data",
    "retention_expired",
)

_SEVERITY = {
    "projection_missing": "error",
    "schema_version_mismatch": "error",
    "migration_gap": "error",
    "migration_checksum_mismatch": "error",
    "invalid_payload": "error",
    "schema_violation": "error",
    "missing_provenance": "error",
    "orphan_edge": "error",
    "orphan_record": "error",
    "missing_ref": "error",
    "provenance_stale": "warning",
    "dangling_artifact": "error",
    "artifact_checksum_mismatch": "error",
    "orphan_artifact": "warning",
    "duplicate_record": "warning",
    "unredacted_sensitive_data": "critical",
    "retention_expired": "warning",
    "artifact_scan_truncated": "info",
}


def _severity_of(code: str) -> str:
    return _SEVERITY.get(code, "warning")


def _finish(report: dict[str, Any]) -> dict[str, Any]:
    issues = report["issues"]
    for issue in issues:
        issue["severity"] = issue.get("severity") or _severity_of(issue["code"])
    # Severity totals come from the full per-code counts (the issue list is
    # capped for readability), so totals stay accurate on large projections.
    severity_counts = {"critical": 0, "error": 0, "warning": 0, "info": 0}
    for code, count in report["issue_counts"].items():
        sev = _severity_of(code)
        severity_counts[sev] = severity_counts.get(sev, 0) + int(count)
    report["severity_counts"] = severity_counts
    report["ok"] = severity_counts["critical"] == 0 and severity_counts["error"] == 0 and report.get("initialized", False)
    report["strict_ok"] = (
        report["ok"] and severity_counts["warning"] == 0 and severity_counts["info"] == 0
    )
    report["issues_truncated"] = sum(report["issue_counts"].values()) > len(issues)
    return report


__all__ = ["run_quality", "_CHECK_ORDER"]
