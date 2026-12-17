"""Consistent backup / restore for the data base projection.

A backup is a directory containing:

``data_platform.db``   consistent SQLite snapshot (sqlite3 online backup API)
``export.jsonl``       redacted JSONL export taken **from the snapshot**
``artifacts/...``      copies of registered artifacts that still exist
``manifest.json``      format/schema version + sha256 of every file + counts

Restore verifies every checksum, the SQLite ``integrity_check``, schema version
and record counts before replacing the target projection.  Corruption (tampered
file, missing file, broken DB, mismatched manifest) fails closed with
:class:`BackupCorruptionError` and leaves the current projection untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .models import BACKUP_FORMAT, DATA_PLATFORM_SCHEMA_VERSION, iso_from_epoch, now_iso, now_ts
from .store import DataStore, DEFAULT_BACKUP_SUBDIR, DEFAULT_RELATIVE_DB

TOOL_VERSION = "partner.data_platform/1"


class BackupError(RuntimeError):
    """Backup could not be created or read."""


class BackupCorruptionError(BackupError):
    """Backup verification failed; nothing was restored."""


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_entry(path: Path, *, root: Path | None = None) -> dict[str, Any]:
    rel = str(path.relative_to(root)) if root is not None else path.name
    return {"path": rel, "sha256": _file_sha256(path), "bytes": path.stat().st_size}


def _db_integrity(db_path: Path) -> dict[str, Any]:
    """Run SQLite integrity + schema checks on a snapshot/restored DB."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
    try:
        integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
        ok = integrity == ["ok"]
        version = 0
        tables: list[str] = []
        counts: dict[str, int] = {}
        try:
            row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
            version = int(row[0]) if row else 0
            tables = sorted(
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            )
            for table in ("records", "edges", "provenance_refs", "artifacts", "record_versions"):
                if table in tables:
                    counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            counts["records_live"] = int(
                conn.execute("SELECT COUNT(*) FROM records WHERE deleted_at IS NULL").fetchone()[0]
            )
        except sqlite3.Error:
            pass
        return {"ok": ok, "integrity": integrity[:5], "schema_version": version,
                "tables": tables, "counts": counts}
    finally:
        conn.close()


def _bundle_to_jsonl(bundle: Mapping[str, Any]) -> str:
    lines: list[str] = []
    manifest = {k: v for k, v in bundle.items()
                if k not in {"records", "edges", "provenance", "artifacts", "versions"}}
    lines.append(json.dumps({"kind": "manifest", "data": manifest}, ensure_ascii=False,
                            sort_keys=True))
    for section in ("records", "edges", "provenance", "artifacts", "versions"):
        for item in bundle.get(section) or []:
            lines.append(json.dumps({"kind": section, "data": item}, ensure_ascii=False,
                                    sort_keys=True, default=str))
    return "\n".join(lines) + "\n"


def backup_root(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / "state" / "data_platform" / DEFAULT_BACKUP_SUBDIR


def create_backup(
    store: DataStore,
    *,
    out_dir: str | Path | None = None,
    label: str = "",
    include_artifacts: bool = True,
    redact: bool = True,
) -> dict[str, Any]:
    """Create a consistent backup directory and return its manifest."""
    store.ensure_ready()
    if not store.db_path.exists():
        raise BackupError("projection database does not exist; import data before backing up")
    root = Path(out_dir).expanduser().resolve() if out_dir else backup_root(store.workspace)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_id = f"bk_{stamp}_{uuid.uuid4().hex[:6]}"
    target = root / backup_id
    if target.exists():
        raise BackupError(f"backup directory already exists: {target}")
    target.mkdir(parents=True, exist_ok=False)
    file_paths: list[Path] = []
    try:
        # 1) consistent snapshot via the SQLite online backup API.
        snapshot = target / "data_platform.db"
        src = sqlite3.connect(str(store.db_path), timeout=30.0)
        dst = sqlite3.connect(str(snapshot))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")
            dst.commit()
        finally:
            dst.close()
            src.close()
        # 1b) when redaction is requested, scrub the snapshot copy in place so
        #     a backup never carries raw secrets even if the projection was
        #     imported with --no-redact.  The live projection is untouched.
        scrub_report: dict[str, Any] | None = None
        if redact:
            scrub_store = DataStore(store.workspace, db_path=snapshot, auto_migrate=False,
                                    manage_wal=False)
            scrub_report = scrub_store.redact_existing(dry_run=False)
            # Ensure the snapshot is a single self-contained DB file.
            sidecar_cleanup = sqlite3.connect(str(snapshot))
            try:
                sidecar_cleanup.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                sidecar_cleanup.execute("PRAGMA journal_mode = DELETE")
                sidecar_cleanup.commit()
            finally:
                sidecar_cleanup.close()
            for sidecar in (snapshot.with_name(snapshot.name + "-wal"),
                            snapshot.with_name(snapshot.name + "-shm")):
                try:
                    sidecar.unlink()
                except FileNotFoundError:
                    pass
        snap_check = _db_integrity(snapshot)
        if not snap_check["ok"]:
            raise BackupError(f"snapshot failed integrity_check: {snap_check['integrity']}")
        file_paths.append(snapshot)

        # 2) redacted export taken from the *snapshot* (read-only, so the
        #    snapshot bytes never change), not the live DB: DB and export
        #    describe the same point in time.
        snap_store = DataStore(store.workspace, db_path=snapshot, auto_migrate=False, read_only=True)
        bundle = snap_store.export_bundle(redact=redact)
        export_path = target / "export.jsonl"
        export_path.write_text(_bundle_to_jsonl(bundle), encoding="utf-8")
        file_paths.append(export_path)

        # 3) artifacts that are present on disk and inside the workspace.
        artifacts: list[dict[str, Any]] = []
        missing_artifacts: list[str] = []
        if include_artifacts:
            conn = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True, timeout=30.0)
            conn.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in conn.execute("SELECT * FROM artifacts ORDER BY artifact_id")]
            finally:
                conn.close()
            for art in rows:
                resolved = store._resolve_artifact_path(art["path"], art["relative_path"] or "")
                if not resolved.is_file():
                    missing_artifacts.append(art["artifact_id"])
                    continue
                try:
                    rel = str(resolved.relative_to(store.workspace))
                except ValueError:
                    rel = art["relative_path"] or resolved.name
                sha = _file_sha256(resolved)
                if art["sha256"] and sha != art["sha256"]:
                    # Do not back up a file that no longer matches its registration.
                    missing_artifacts.append(art["artifact_id"])
                    continue
                backup_rel = f"artifacts/{art['artifact_id']}/{resolved.name}"
                dest = target / backup_rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(resolved, dest)
                file_paths.append(dest)
                artifacts.append({
                    "artifact_id": art["artifact_id"],
                    "workspace_path": rel,
                    "backup_path": backup_rel,
                    "sha256": sha,
                    "bytes": resolved.stat().st_size,
                })

        counts = snap_store.counts()
        files = [_file_entry(path, root=target) for path in file_paths]
        manifest: dict[str, Any] = {
            "format": BACKUP_FORMAT,
            "backup_id": backup_id,
            "label": str(label or "")[:120],
            "created_at": now_iso(),
            "created_at_epoch": now_ts(),
            "tool_version": TOOL_VERSION,
            "schema_version": DATA_PLATFORM_SCHEMA_VERSION,
            "source_workspace": str(store.workspace),
            "redaction": "applied" if redact else "none",
            "redaction_scrubbed_records": int((scrub_report or {}).get("redacted_count") or 0),
            "db": {
                "file": "data_platform.db",
                "sha256": files[0]["sha256"],
                "bytes": files[0]["bytes"],
                "integrity": snap_check["integrity"],
                "schema_version": snap_check["schema_version"],
                "counts": snap_check["counts"],
            },
            "export": {"file": "export.jsonl", "sha256": files[1]["sha256"],
                       "bytes": files[1]["bytes"], "format": bundle["format"]},
            "artifacts": artifacts,
            "missing_artifacts": missing_artifacts,
            "counts": counts,
            "files": files,
            "restore_hint": "python -m partner.data_platform restore --backup <this dir> --workspace <target>",
        }
        manifest_path = target / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
                                 encoding="utf-8")
        manifest["backup_dir"] = str(target)
        return manifest
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


def verify_backup(backup_dir: str | Path) -> dict[str, Any]:
    """Verify a backup directory without modifying anything."""
    root = Path(backup_dir).expanduser().resolve()
    problems: list[str] = []
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "backup_dir": str(root), "problems": ["manifest.json missing"]}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "backup_dir": str(root), "problems": [f"manifest unreadable: {exc}"]}
    if not isinstance(manifest, dict):
        return {"ok": False, "backup_dir": str(root), "problems": ["manifest is not an object"]}
    if manifest.get("format") != BACKUP_FORMAT:
        problems.append(f"unexpected backup format: {manifest.get('format')!r}")
    if int(manifest.get("schema_version") or 0) != DATA_PLATFORM_SCHEMA_VERSION:
        problems.append(
            f"backup schema v{manifest.get('schema_version')} != current v{DATA_PLATFORM_SCHEMA_VERSION}"
        )
    files = manifest.get("files") if isinstance(manifest.get("files"), list) else []
    if not files:
        problems.append("manifest lists no files")
    for entry in files:
        if not isinstance(entry, dict) or not entry.get("path"):
            problems.append("malformed file entry in manifest")
            continue
        path = root / str(entry["path"])
        if not path.is_file():
            problems.append(f"missing file: {entry['path']}")
            continue
        actual = _file_sha256(path)
        if actual != entry.get("sha256"):
            problems.append(
                f"checksum mismatch: {entry['path']} expected {str(entry.get('sha256'))[:12]}… "
                f"actual {actual[:12]}…"
            )
        if entry.get("bytes") is not None and path.stat().st_size != int(entry["bytes"]):
            problems.append(f"size mismatch: {entry['path']}")
    db_info = manifest.get("db") if isinstance(manifest.get("db"), dict) else {}
    db_path = root / str(db_info.get("file") or "data_platform.db")
    db_check: dict[str, Any] = {}
    if db_path.is_file() and not any(p.startswith("checksum mismatch") or p.startswith("size mismatch")
                                     for p in problems if db_path.name in p):
        try:
            db_check = _db_integrity(db_path)
            if not db_check["ok"]:
                problems.append(f"sqlite integrity_check failed: {db_check['integrity']}")
            if db_check["schema_version"] != DATA_PLATFORM_SCHEMA_VERSION:
                problems.append(
                    f"snapshot schema v{db_check['schema_version']} != v{DATA_PLATFORM_SCHEMA_VERSION}"
                )
            expected_counts = db_info.get("counts") if isinstance(db_info.get("counts"), dict) else {}
            for key, value in expected_counts.items():
                if key in db_check["counts"] and db_check["counts"][key] != int(value):
                    problems.append(
                        f"snapshot count mismatch for {key}: manifest {value} vs db {db_check['counts'][key]}"
                    )
        except sqlite3.Error as exc:
            problems.append(f"snapshot unreadable: {exc}")
    elif not db_path.is_file():
        problems.append("snapshot data_platform.db missing")
    # artifact copies listed in manifest
    for art in manifest.get("artifacts") or []:
        if not isinstance(art, dict):
            continue
        backup_file = root / str(art.get("backup_path") or "")
        if not backup_file.is_file():
            problems.append(f"missing backed-up artifact: {art.get('backup_path')}")
        elif _file_sha256(backup_file) != art.get("sha256"):
            problems.append(f"artifact checksum mismatch: {art.get('backup_path')}")
    return {
        "ok": not problems,
        "backup_dir": str(root),
        "backup_id": manifest.get("backup_id") or "",
        "problems": problems,
        "manifest": manifest,
        "db_check": db_check,
        "verified_files": len(files),
    }


def restore_backup(
    backup_dir: str | Path,
    workspace: str | Path,
    *,
    verify_only: bool = False,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Verify and restore a backup into ``workspace``.

    Raises :class:`BackupCorruptionError` when verification fails; the target
    projection is never touched in that case.
    """
    verification = verify_backup(backup_dir)
    if not verification["ok"]:
        raise BackupCorruptionError(
            "backup verification failed: " + "; ".join(verification["problems"][:10])
        )
    manifest = verification["manifest"]
    root = Path(backup_dir).expanduser().resolve()
    if verify_only:
        return {
            "ok": True,
            "verified": True,
            "restored": False,
            "backup_id": manifest.get("backup_id"),
            "backup_dir": str(root),
            "files_verified": verification["verified_files"],
        }
    target_ws = Path(workspace).expanduser().resolve()
    target_db = target_ws / DEFAULT_RELATIVE_DB
    target_db.parent.mkdir(parents=True, exist_ok=True)
    src_db = root / str((manifest.get("db") or {}).get("file") or "data_platform.db")

    # 1) restore the snapshot atomically.
    tmp_db = target_db.with_suffix(".db.restore.tmp")
    shutil.copy2(src_db, tmp_db)
    for sidecar in (target_db.with_name(target_db.name + "-wal"),
                    target_db.with_name(target_db.name + "-shm")):
        try:
            sidecar.unlink()
        except FileNotFoundError:
            pass
    os.replace(tmp_db, target_db)

    # 2) restore artifact files into the target workspace.
    restored_artifacts: list[dict[str, Any]] = []
    skipped_artifacts: list[dict[str, Any]] = []
    conflicts: list[str] = []
    for art in manifest.get("artifacts") or []:
        rel_path = str(art.get("workspace_path") or "")
        if not rel_path:
            continue
        dest = (target_ws / rel_path).resolve()
        try:
            dest.relative_to(target_ws)
        except ValueError:
            conflicts.append(f"artifact path escapes workspace: {rel_path}")
            continue
        src = root / str(art.get("backup_path") or "")
        if dest.is_file():
            if _file_sha256(dest) == art.get("sha256"):
                skipped_artifacts.append({"artifact_id": art.get("artifact_id"), "path": rel_path,
                                          "reason": "already present with matching sha256"})
                continue
            if not overwrite:
                conflicts.append(f"artifact exists with different content: {rel_path}")
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        if _file_sha256(dest) != art.get("sha256"):
            raise BackupCorruptionError(f"restored artifact checksum mismatch: {rel_path}")
        restored_artifacts.append({"artifact_id": art.get("artifact_id"), "path": rel_path,
                                   "sha256": art.get("sha256")})
    if conflicts:
        raise BackupCorruptionError("restore conflicts: " + "; ".join(conflicts[:10]))

    # 3) post-restore verification against the manifest.
    post = _db_integrity(target_db)
    expected_counts = (manifest.get("db") or {}).get("counts") or {}
    counts_match = all(
        post["counts"].get(key) == int(value) for key, value in expected_counts.items()
    )
    restored_store = DataStore(target_ws, db_path=target_db, auto_migrate=False)
    report = {
        "ok": bool(post["ok"] and counts_match),
        "verified": True,
        "restored": True,
        "backup_id": manifest.get("backup_id"),
        "backup_dir": str(root),
        "target_workspace": str(target_ws),
        "target_db": str(target_db),
        "db_sha256": _file_sha256(target_db),
        "counts": restored_store.counts(),
        "artifacts_restored": restored_artifacts,
        "artifacts_skipped": skipped_artifacts,
        "missing_artifacts_in_backup": manifest.get("missing_artifacts") or [],
        "post_restore": {
            "integrity_check": post["integrity"],
            "schema_version": post["schema_version"],
            "counts_match_manifest": counts_match,
            "manifest_counts": expected_counts,
            "actual_counts": post["counts"],
        },
    }
    if not report["ok"]:
        raise BackupCorruptionError(
            f"post-restore verification failed: integrity={post['integrity']} counts_match={counts_match}"
        )
    return report


def list_backups(workspace: str | Path, root: str | Path | None = None) -> list[dict[str, Any]]:
    base = Path(root).expanduser().resolve() if root else backup_root(workspace)
    out: list[dict[str, Any]] = []
    if not base.is_dir():
        return out
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        manifest_path = child / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "backup_id": manifest.get("backup_id") or child.name,
            "dir": str(child),
            "created_at": manifest.get("created_at") or iso_from_epoch(
                manifest.get("created_at_epoch") if isinstance(manifest.get("created_at_epoch"), (int, float)) else None
            ),
            "label": manifest.get("label") or "",
            "counts": manifest.get("counts") or {},
            "schema_version": manifest.get("schema_version"),
            "db_sha256": (manifest.get("db") or {}).get("sha256") or "",
        })
    return out


__all__ = [
    "BackupCorruptionError",
    "BackupError",
    "backup_root",
    "create_backup",
    "list_backups",
    "restore_backup",
    "verify_backup",
]
