"""SQLite projection store for the data base: schema, migrations, search, lineage.

Why a dedicated SQLite file under ``<workspace>/state/data_platform/``?

* The authoritative stores (session JSONL, job SQLite, event JSONL, evidence
  ledger, eval run JSON) stay untouched and remain the source of truth.
* Cross-entity search, lineage and quality checks need one indexed view; the
  file is a **rebuildable projection** (``migrate`` / re-import reconstructs
  it from the canonical stores) and records provenance back to them.
* It is not a second runtime database: no runtime code reads from it for
  execution, and deleting it never loses canonical data.

Migrations are versioned and recorded in ``schema_meta`` / ``migrations``.
Schema v2 adds the FTS5 search index plus redaction/retention audit logs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .models import (
    DATA_PLATFORM_SCHEMA_VERSION,
    DEFAULT_RETENTION_DAYS,
    ENTITY_TYPES,
    EXPORT_FORMAT,
    ImportReport,
    RecordDraft,
    canonical_json,
    iso_from_epoch,
    now_iso,
    now_ts,
    record_id_for,
    sha256_json,
    sha256_text,
    to_epoch,
)
from .redaction import (
    redact_record_payload,
    redact_text,
    scan_text,
    scan_value,
)

DEFAULT_RELATIVE_DB = Path("state/data_platform/data_platform.db")
DEFAULT_BACKUP_SUBDIR = "backups"
MAX_SEARCH_LIMIT = 100
MAX_LINEAGE_DEPTH = 5
MAX_EXPORT_RECORDS = 20000
MAX_FTS_PAYLOAD = 100_000


class DataPlatformError(RuntimeError):
    """Base error for data base operations."""


class SchemaVersionError(DataPlatformError):
    """The projection schema is behind the code and auto-migration is off."""


class RedactionVerificationError(DataPlatformError):
    """Sensitive data remained after redaction; export fails closed."""


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_V1_TABLES = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    record_id      TEXT PRIMARY KEY,
    entity_type    TEXT NOT NULL,
    canonical_id   TEXT NOT NULL,
    source_system  TEXT NOT NULL,
    source_ref     TEXT NOT NULL DEFAULT '',
    source_version TEXT NOT NULL DEFAULT '',
    workspace      TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    content_text   TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT '',
    created_at     REAL,
    updated_at     REAL,
    imported_at    REAL NOT NULL,
    version        INTEGER NOT NULL DEFAULT 1,
    sha256         TEXT NOT NULL,
    payload_json   TEXT NOT NULL,
    redacted       INTEGER NOT NULL DEFAULT 0,
    deleted_at     REAL,
    UNIQUE (entity_type, canonical_id)
);
CREATE INDEX IF NOT EXISTS idx_records_type_canonical
    ON records(entity_type, canonical_id);
CREATE INDEX IF NOT EXISTS idx_records_type_updated
    ON records(entity_type, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_records_created
    ON records(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_records_source
    ON records(source_system, source_ref);
CREATE INDEX IF NOT EXISTS idx_records_sha
    ON records(entity_type, sha256);

CREATE TABLE IF NOT EXISTS record_versions (
    record_id    TEXT NOT NULL,
    version      INTEGER NOT NULL,
    sha256       TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    content_text TEXT NOT NULL DEFAULT '',
    source_ref   TEXT NOT NULL DEFAULT '',
    recorded_at  REAL NOT NULL,
    PRIMARY KEY (record_id, version)
);

CREATE TABLE IF NOT EXISTS provenance_refs (
    ref_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id  TEXT NOT NULL,
    ref_type   TEXT NOT NULL DEFAULT 'source',
    ref        TEXT NOT NULL,
    sha256     TEXT NOT NULL DEFAULT '',
    version    TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_provenance_unique
    ON provenance_refs(record_id, ref_type, ref);
CREATE INDEX IF NOT EXISTS idx_provenance_record
    ON provenance_refs(record_id);

CREATE TABLE IF NOT EXISTS edges (
    edge_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    from_record_id TEXT NOT NULL,
    to_record_id   TEXT NOT NULL,
    relation       TEXT NOT NULL,
    created_at     REAL NOT NULL,
    UNIQUE (from_record_id, to_record_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_edges_from ON edges(from_record_id);
CREATE INDEX IF NOT EXISTS idx_edges_to ON edges(to_record_id);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id   TEXT PRIMARY KEY,
    record_id     TEXT NOT NULL DEFAULT '',
    job_id        TEXT NOT NULL DEFAULT '',
    flow_id       TEXT NOT NULL DEFAULT '',
    kind          TEXT NOT NULL DEFAULT '',
    purpose       TEXT NOT NULL DEFAULT '',
    path          TEXT NOT NULL,
    relative_path TEXT NOT NULL DEFAULT '',
    byte_size     INTEGER NOT NULL DEFAULT 0,
    sha256        TEXT NOT NULL DEFAULT '',
    media_type    TEXT NOT NULL DEFAULT '',
    state         TEXT NOT NULL DEFAULT 'present',
    source_system TEXT NOT NULL DEFAULT 'workspace',
    created_at    REAL,
    imported_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_job ON artifacts(job_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_path ON artifacts(path);

CREATE TABLE IF NOT EXISTS import_batches (
    batch_id      TEXT PRIMARY KEY,
    imported_at   REAL NOT NULL,
    source        TEXT NOT NULL,
    format        TEXT NOT NULL DEFAULT '',
    record_count  INTEGER NOT NULL DEFAULT 0,
    edge_count    INTEGER NOT NULL DEFAULT 0,
    artifact_count INTEGER NOT NULL DEFAULT 0,
    redacted_count INTEGER NOT NULL DEFAULT 0,
    detail_json   TEXT NOT NULL DEFAULT '{}'
);
"""

_V2_TABLES = """
CREATE TABLE IF NOT EXISTS redaction_log (
    log_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at            REAL NOT NULL,
    mode          TEXT NOT NULL DEFAULT 'scrub',
    target        TEXT NOT NULL,
    rule          TEXT NOT NULL DEFAULT '',
    before_sha256 TEXT NOT NULL DEFAULT '',
    after_sha256  TEXT NOT NULL DEFAULT '',
    dry_run       INTEGER NOT NULL DEFAULT 0,
    detail_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_redaction_target ON redaction_log(target, at);

CREATE TABLE IF NOT EXISTS retention_log (
    log_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at                 REAL NOT NULL,
    policy_json        TEXT NOT NULL DEFAULT '{}',
    dry_run            INTEGER NOT NULL DEFAULT 0,
    deleted_records    INTEGER NOT NULL DEFAULT 0,
    deleted_edges      INTEGER NOT NULL DEFAULT 0,
    deleted_provenance INTEGER NOT NULL DEFAULT 0,
    deleted_artifacts  INTEGER NOT NULL DEFAULT 0,
    detail_json        TEXT NOT NULL DEFAULT '{}'
);
"""

_FTS_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5("
    "record_id UNINDEXED, entity_type UNINDEXED, title, content_text, payload_text, "
    "tokenize='trigram')"
)
_FTS_FALLBACK_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5("
    "record_id UNINDEXED, entity_type UNINDEXED, title, content_text, payload_text)"
)


def _run_script(conn: sqlite3.Connection, script: str) -> None:
    """Execute DDL statements one by one so they stay inside our transaction.

    ``sqlite3.executescript`` implicitly commits a pending transaction, which
    would make a migration non-atomic; our DDL scripts contain no semicolons
    inside literals, so a simple split is safe here.
    """
    for statement in script.split(";"):
        cleaned = statement.strip()
        if cleaned:
            conn.execute(cleaned)


def _apply_v1(conn: sqlite3.Connection) -> None:
    _run_script(conn, _V1_TABLES)


def _apply_v2(conn: sqlite3.Connection) -> None:
    try:
        conn.execute(_FTS_SQL)
        tokenizer = "trigram"
    except sqlite3.OperationalError:
        conn.execute(_FTS_FALLBACK_SQL)
        tokenizer = "unicode61"
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('fts_tokenizer', ?)",
        (tokenizer,),
    )
    _run_script(conn, _V2_TABLES)


#: version -> (name, apply function).  Checksums are derived from the source
#: so a migration record proves which DDL was applied.
def _migration_checksum(fn: Any) -> str:
    import inspect

    return sha256_text(inspect.getsource(fn))


MIGRATIONS: dict[int, tuple[str, Any]] = {
    1: ("unified entities, edges, provenance, artifacts, import batches", _apply_v1),
    2: ("fts5 search index, redaction log, retention log", _apply_v2),
}


def existing_version_has_sha(conn: sqlite3.Connection, record_id: str, sha: str) -> bool:
    """True when ``sha`` is already stored as one of this record's versions."""
    try:
        row = conn.execute(
            "SELECT 1 FROM record_versions WHERE record_id = ? AND sha256 = ?",
            (record_id, sha),
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class DataStore:
    """Low-level projection store.  All public operations open a short-lived
    SQLite connection so the store is safe across web worker threads."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        db_path: str | Path | None = None,
        auto_migrate: bool = True,
        read_only: bool = False,
        manage_wal: bool = True,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.db_path = Path(db_path).expanduser().resolve() if db_path else self.workspace / DEFAULT_RELATIVE_DB
        self.auto_migrate = auto_migrate
        self.read_only = read_only
        # Snapshot/scratch copies (backup) must not be converted to WAL: we want
        # a single self-contained ``.db`` file with no -wal/-shm sidecars.
        self.manage_wal = manage_wal

    # -- connections ------------------------------------------------------
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30.0,
                                   isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout = 30000")
                yield conn
            finally:
                try:
                    conn.close()
                except Exception:  # pragma: no cover - defensive
                    pass
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if self.manage_wal:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA busy_timeout = 30000")
            yield conn
        finally:
            try:
                conn.close()
            except Exception:  # pragma: no cover - defensive
                pass

    def _meta(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        try:
            row = conn.execute("SELECT value FROM schema_meta WHERE key = ?", (key,)).fetchone()
        except sqlite3.OperationalError:
            return default
        return str(row["value"]) if row is not None else default

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def _table_exists(self, conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?", (name,)
        ).fetchone()
        return row is not None

    def _fts_mode(self, conn: sqlite3.Connection) -> str:
        """Return 'trigram', 'unicode61' or '' when the FTS index is absent."""
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'records_fts'"
        ).fetchone()
        if row is None:
            return ""
        sql = str(row["sql"] or "")
        return "trigram" if "trigram" in sql else "unicode61"

    # -- migrations -------------------------------------------------------
    def schema_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "expected_version": DATA_PLATFORM_SCHEMA_VERSION,
            "schema_version": 0,
            "applied_migrations": [],
            "pending_migrations": sorted(MIGRATIONS),
            "needs_migration": True,
        }
        if not self.db_path.exists():
            return state
        with self.connect() as conn:
            version = int(self._meta(conn, "schema_version", "0") or 0)
            applied: list[dict[str, Any]] = []
            if self._table_exists(conn, "migrations"):
                for row in conn.execute("SELECT * FROM migrations ORDER BY version"):
                    applied.append({
                        "version": row["version"],
                        "name": row["name"],
                        "checksum": row["checksum"],
                        "applied_at": iso_from_epoch(row["applied_at"]),
                    })
            state.update({
                "schema_version": version,
                "applied_migrations": applied,
                "pending_migrations": [v for v in sorted(MIGRATIONS) if v > version],
                "needs_migration": version < DATA_PLATFORM_SCHEMA_VERSION,
            })
        return state

    def migrate(self, target_version: int | None = None) -> dict[str, Any]:
        """Apply pending migrations up to ``target_version`` (default latest)."""
        target = int(target_version if target_version is not None else DATA_PLATFORM_SCHEMA_VERSION)
        if target < 1 or target > DATA_PLATFORM_SCHEMA_VERSION:
            raise DataPlatformError(f"invalid migration target {target}")
        with self.connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "checksum TEXT NOT NULL, applied_at REAL NOT NULL);"
            )
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = int(self._meta(conn, "schema_version", "0") or 0)
                applied: list[int] = []
                for version in sorted(MIGRATIONS):
                    if version <= current or version > target:
                        continue
                    name, fn = MIGRATIONS[version]
                    fn(conn)
                    conn.execute(
                        "INSERT OR REPLACE INTO migrations(version, name, checksum, applied_at) "
                        "VALUES (?, ?, ?, ?)",
                        (version, name, _migration_checksum(fn), now_ts()),
                    )
                    conn.execute(
                        "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(version),),
                    )
                    if current == 0 and version == 1:
                        self._set_meta(conn, "created_at", str(now_ts()))
                        self._set_meta(conn, "workspace", str(self.workspace))
                    current = version
                    applied.append(version)
                if current < target:  # target beyond known migrations
                    raise DataPlatformError(
                        f"migration target {target} is beyond current schema {current}"
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return {"from_version": int(current) - len(applied), "to_version": current, "applied": applied}

    def ensure_ready(self) -> None:
        """Auto-migrate when enabled; otherwise require the current schema."""
        if self.read_only:
            if not self.db_path.exists():
                raise DataPlatformError(f"projection database missing: {self.db_path}")
            state = self.schema_state()
            if state["needs_migration"]:
                raise SchemaVersionError(
                    f"projection schema {state['schema_version']} is behind expected "
                    f"{DATA_PLATFORM_SCHEMA_VERSION}; run migrate()"
                )
            return
        if not self.db_path.exists():
            if self.auto_migrate:
                self.migrate()
                return
            # Read-only inspection of a missing projection: create nothing.
            return
        state = self.schema_state()
        if state["needs_migration"]:
            if not self.auto_migrate:
                raise SchemaVersionError(
                    f"projection schema {state['schema_version']} is behind expected "
                    f"{DATA_PLATFORM_SCHEMA_VERSION}; run migrate()"
                )
            self.migrate()

    def _ready_conn(self) -> sqlite3.Connection:
        self.ensure_ready()
        if not self.db_path.exists():
            # auto_migrate=False on a missing DB: build in memory-like temp path
            raise DataPlatformError(f"projection database missing: {self.db_path}")
        if self.read_only:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30.0,
                                   isolation_level=None)
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    # -- FTS helpers ------------------------------------------------------
    def _fts_sync(self, conn: sqlite3.Connection, record: Mapping[str, Any] | sqlite3.Row) -> None:
        if not self._table_exists(conn, "records_fts"):
            return
        record = dict(record)
        try:
            conn.execute("DELETE FROM records_fts WHERE record_id = ?", (record["record_id"],))
            conn.execute(
                "INSERT INTO records_fts(record_id, entity_type, title, content_text, payload_text) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    record["record_id"],
                    record["entity_type"],
                    record.get("title") or "",
                    record.get("content_text") or "",
                    str(record.get("payload_json") or "")[:MAX_FTS_PAYLOAD],
                ),
            )
        except sqlite3.OperationalError:  # pragma: no cover - FTS unavailable
            pass

    # -- write path -------------------------------------------------------
    def upsert_record(self, draft: RecordDraft, *, redact: bool = True) -> tuple[str, str, int]:
        """Insert/update one record.  Returns ``(record_id, outcome, version)``."""
        problems = draft.validate()
        if problems:
            raise DataPlatformError("invalid record: " + "; ".join(problems))
        payload = dict(draft.payload)
        title = str(draft.title or "")
        content_text = str(draft.content_text or "")
        changed_fields = 0
        if redact:
            clean_payload, changed = redact_record_payload(payload)
            payload = clean_payload
            changed_fields += changed
            clean_title = redact_text(title)
            clean_text = redact_text(content_text)
            if clean_title != title:
                changed_fields += 1
            if clean_text != content_text:
                changed_fields += 1
            title, content_text = clean_title, clean_text
        payload_json = canonical_json(payload)
        sha = sha256_json({"payload": payload, "title": title, "content_text": content_text})
        record_id = record_id_for(draft.entity_type, draft.canonical_id)
        updated_at = draft.updated_at or draft.created_at or now_ts()
        created_at = draft.created_at or updated_at
        now = now_ts()
        provenance = list(draft.provenance or [])
        if not provenance:
            provenance = [{
                "ref_type": "source",
                "ref": draft.source_ref or f"{draft.source_system}:{draft.canonical_id}",
                "sha256": sha256_json(draft.payload),
                "version": draft.source_version,
                "detail": {},
            }]

        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM records WHERE record_id = ?", (record_id,)
            ).fetchone()
            outcome = "created"
            version = int(draft.version or 0) or 1
            if existing is None:
                conn.execute(
                    "INSERT INTO records(record_id, entity_type, canonical_id, source_system, "
                    "source_ref, source_version, workspace, title, content_text, status, "
                    "created_at, updated_at, imported_at, version, sha256, payload_json, "
                    "redacted, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                    (
                        record_id, draft.entity_type, draft.canonical_id, draft.source_system,
                        draft.source_ref, draft.source_version, str(self.workspace),
                        title, content_text, draft.status, created_at, updated_at, now,
                        version, sha, payload_json, 1 if (redact or draft.redacted) else 0,
                    ),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO record_versions(record_id, version, sha256, "
                    "payload_json, title, content_text, source_ref, recorded_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (record_id, version, sha, payload_json, title, content_text,
                     draft.source_ref, now),
                )
            elif str(existing["sha256"]) == sha:
                outcome = "unchanged"
                # Same content: keep the live row, but honour a bundle import
                # that explicitly carries a newer version number.
                version = max(int(existing["version"]), int(draft.version or 0) or int(existing["version"]))
                if version != int(existing["version"]):
                    conn.execute(
                        "INSERT OR IGNORE INTO record_versions(record_id, version, sha256, "
                        "payload_json, title, content_text, source_ref, recorded_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (record_id, version, sha, payload_json, title, content_text,
                         draft.source_ref, now),
                    )
                conn.execute(
                    "UPDATE records SET source_ref = ?, source_version = ?, updated_at = ?, "
                    "version = ?, deleted_at = NULL, redacted = MAX(redacted, ?) "
                    "WHERE record_id = ?",
                    (draft.source_ref or existing["source_ref"],
                     draft.source_version or existing["source_version"],
                     max(float(existing["updated_at"] or 0), updated_at),
                     version,
                     1 if (redact or draft.redacted) else 0,
                     record_id),
                )
            elif int(draft.version or 0) == 0 and existing_version_has_sha(
                conn, record_id, sha
            ):
                # Re-importing a source whose content is an older version of a
                # record that was later enriched by another importer (e.g.
                # subagent session events v1 vs native subagent record v2) must
                # not downgrade the live row or bump versions.
                outcome = "unchanged"
                conn.execute(
                    "UPDATE records SET source_ref = ?, source_version = ?, updated_at = ?, "
                    "deleted_at = NULL, redacted = MAX(redacted, ?) WHERE record_id = ?",
                    (draft.source_ref or existing["source_ref"],
                     draft.source_version or existing["source_version"],
                     max(float(existing["updated_at"] or 0), updated_at),
                     1 if (redact or draft.redacted) else 0,
                     record_id),
                )
            else:
                outcome = "updated"
                version = max(int(existing["version"]) + 1, int(draft.version or 0))
                conn.execute(
                    "UPDATE records SET entity_type=?, canonical_id=?, source_system=?, "
                    "source_ref=?, source_version=?, workspace=?, title=?, content_text=?, "
                    "status=?, created_at=?, updated_at=?, imported_at=?, version=?, sha256=?, "
                    "payload_json=?, redacted=?, deleted_at=NULL WHERE record_id=?",
                    (
                        draft.entity_type, draft.canonical_id, draft.source_system,
                        draft.source_ref, draft.source_version, str(self.workspace),
                        title, content_text, draft.status, created_at, updated_at, now,
                        version, sha, payload_json,
                        1 if (redact or draft.redacted) else 0, record_id,
                    ),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO record_versions(record_id, version, sha256, "
                    "payload_json, title, content_text, source_ref, recorded_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (record_id, version, sha, payload_json, title, content_text,
                     draft.source_ref, now),
                )
            for item in provenance:
                detail = item.get("detail") if isinstance(item.get("detail"), Mapping) else {}
                conn.execute(
                    "INSERT OR IGNORE INTO provenance_refs(record_id, ref_type, ref, sha256, "
                    "version, detail_json, created_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        record_id,
                        str(item.get("ref_type") or "source"),
                        str(item.get("ref") or draft.source_ref or draft.source_system),
                        str(item.get("sha256") or ""),
                        str(item.get("version") or ""),
                        canonical_json(detail),
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM records WHERE record_id = ?", (record_id,)).fetchone()
            self._fts_sync(conn, row)
            conn.execute("COMMIT")
            return record_id, outcome, version
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def add_edge(
        self,
        from_record_id: str,
        to_record_id: str,
        relation: str = "belongs_to",
        *,
        require_endpoints: bool = True,
    ) -> bool:
        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if require_endpoints:
                    for rid in (from_record_id, to_record_id):
                        row = conn.execute("SELECT 1 FROM records WHERE record_id = ?", (rid,)).fetchone()
                        if row is None:
                            conn.execute("ROLLBACK")
                            return False
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO edges(from_record_id, to_record_id, relation, created_at) "
                    "VALUES (?,?,?,?)",
                    (from_record_id, to_record_id, relation, now_ts()),
                )
                conn.execute("COMMIT")
                return cursor.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def add_version(
        self,
        record_id: str,
        version: int,
        sha256: str,
        payload: Mapping[str, Any],
        *,
        title: str = "",
        content_text: str = "",
        source_ref: str = "",
    ) -> bool:
        """Seed one historical version row (used by bundle import)."""
        if not record_id or int(version) < 1:
            return False
        conn = self._ready_conn()
        try:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO record_versions(record_id, version, sha256, payload_json, "
                "title, content_text, source_ref, recorded_at) VALUES (?,?,?,?,?,?,?,?)",
                (record_id, int(version), sha256, canonical_json(dict(payload)),
                 title, content_text, source_ref, now_ts()),
            )
            return cursor.rowcount > 0
        finally:
            conn.close()

    def has_edge(self, from_record_id: str, to_record_id: str, relation: str) -> bool:
        if not self.db_path.exists():
            return False
        conn = self._ready_conn()
        try:
            row = conn.execute(
                "SELECT 1 FROM edges WHERE from_record_id=? AND to_record_id=? AND relation=?",
                (from_record_id, to_record_id, relation),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def add_artifact(self, artifact: Mapping[str, Any]) -> bool:
        artifact_id = str(artifact.get("artifact_id") or "").strip()
        path = str(artifact.get("path") or "").strip()
        if not artifact_id or not path:
            return False
        resolved = self._resolve_artifact_path(path, str(artifact.get("relative_path") or ""))
        relative = str(artifact.get("relative_path") or "")
        if not relative:
            try:
                relative = str(resolved.relative_to(self.workspace))
            except ValueError:
                relative = ""
        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "INSERT OR IGNORE INTO artifacts(artifact_id, record_id, job_id, flow_id, kind, "
                "purpose, path, relative_path, byte_size, sha256, media_type, state, "
                "source_system, created_at, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    artifact_id,
                    str(artifact.get("record_id") or ""),
                    str(artifact.get("job_id") or ""),
                    str(artifact.get("flow_id") or ""),
                    str(artifact.get("kind") or ""),
                    str(artifact.get("purpose") or ""),
                    str(resolved),
                    relative,
                    int(artifact.get("byte_size") or 0),
                    str(artifact.get("sha256") or ""),
                    str(artifact.get("media_type") or ""),
                    str(artifact.get("state") or "present"),
                    str(artifact.get("source_system") or "workspace"),
                    to_epoch(artifact.get("created_at")),
                    now_ts(),
                ),
            )
            conn.execute("COMMIT")
            return cursor.rowcount > 0
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _resolve_artifact_path(self, path: str, relative_path: str = "") -> Path:
        if relative_path:
            candidate = self.workspace / relative_path
            if candidate.exists():
                return candidate.resolve()
        raw = Path(path).expanduser()
        if raw.is_absolute():
            return raw
        return (self.workspace / raw).resolve()

    def record_import_batch(self, report: ImportReport, batch_id: str, fmt: str, detail: Mapping[str, Any]) -> None:
        conn = self._ready_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO import_batches(batch_id, imported_at, source, format, "
                "record_count, edge_count, artifact_count, redacted_count, detail_json) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    batch_id, report.imported_at, report.source, fmt,
                    report.records_created + report.records_updated + report.records_unchanged,
                    report.edges_added, report.artifacts_added, report.redacted_fields,
                    canonical_json(detail),
                ),
            )
        finally:
            conn.close()

    # -- read path --------------------------------------------------------
    def get_record(self, record_id: str) -> dict[str, Any] | None:
        if not self.db_path.exists():
            return None
        conn = self._ready_conn()
        try:
            row = conn.execute("SELECT * FROM records WHERE record_id = ?", (record_id,)).fetchone()
            if row is None or row["deleted_at"] is not None:
                return None
            return dict(row)
        finally:
            conn.close()

    def list_records(
        self,
        *,
        entity_type: str = "",
        limit: int = 50,
        offset: int = 0,
        since: float | None = None,
        until: float | None = None,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
        offset = max(0, min(int(offset), 10000))
        where = ["deleted_at IS NULL"]
        params: list[Any] = []
        if entity_type:
            if entity_type not in ENTITY_TYPES:
                raise DataPlatformError(f"unknown entity_type {entity_type!r}")
            where.append("entity_type = ?")
            params.append(entity_type)
        if since is not None:
            where.append("COALESCE(created_at, imported_at) >= ?")
            params.append(float(since))
        if until is not None:
            where.append("COALESCE(created_at, imported_at) <= ?")
            params.append(float(until))
        clause = " AND ".join(where)
        conn = self._ready_conn()
        try:
            total = conn.execute(f"SELECT COUNT(*) AS n FROM records WHERE {clause}", params).fetchone()["n"]
            rows = conn.execute(
                f"SELECT * FROM records WHERE {clause} "
                "ORDER BY COALESCE(updated_at, created_at, imported_at) DESC, record_id ASC "
                "LIMIT ? OFFSET ?",
                [*params, limit + 1, offset],
            ).fetchall()
        finally:
            conn.close()
        items = [_summary_from_row(row) for row in rows[:limit]]
        return {
            "items": items,
            "count": len(items),
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "has_more": len(rows) > limit,
        }

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _fts_expr(self, query: str, mode: str) -> str | None:
        tokens = [token for token in query.split() if token]
        if not tokens:
            return None
        if mode == "trigram":
            if any(len(token) < 3 for token in tokens):
                return None
            return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)
        return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)

    def search(
        self,
        query: str = "",
        *,
        entity_types: Sequence[str] | None = None,
        limit: int = 20,
        offset: int = 0,
        since: float | None = None,
        until: float | None = None,
    ) -> dict[str, Any]:
        """Bounded, indexed full-text search with a LIKE fallback.

        * query is capped at 200 chars, tokens at 16; limit <= 100; offset <= 10000.
        * FTS5 trigram covers substring and CJK queries of length >= 3; shorter
          queries and FTS failures fall back to a bounded LIKE scan.
        """
        raw_query = str(query or "").strip()[:200]
        limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
        offset = max(0, min(int(offset), 10000))
        types = [t for t in (entity_types or []) if t]
        for t in types:
            if t not in ENTITY_TYPES:
                raise DataPlatformError(f"unknown entity_type {t!r}")
        where = ["r.deleted_at IS NULL"]
        params: list[Any] = []
        if types:
            where.append("r.entity_type IN (" + ",".join("?" for _ in types) + ")")
            params.extend(types)
        if since is not None:
            where.append("COALESCE(r.created_at, r.imported_at) >= ?")
            params.append(float(since))
        if until is not None:
            where.append("COALESCE(r.created_at, r.imported_at) <= ?")
            params.append(float(until))
        if not raw_query:
            return self.list_records(
                entity_type=(types[0] if len(types) == 1 else ""),
                limit=limit, offset=offset, since=since, until=until,
            )

        conn = self._ready_conn()
        mode = self._fts_mode(conn)
        expr = self._fts_expr(raw_query, mode) if mode else None
        fts_error = ""
        try:
            if expr:
                try:
                    rows = conn.execute(
                        "SELECT r.* FROM records r JOIN ("
                        "  SELECT record_id FROM records_fts WHERE records_fts MATCH ?"
                        ") f ON f.record_id = r.record_id WHERE " + " AND ".join(where) +
                        " ORDER BY COALESCE(r.updated_at, r.created_at, r.imported_at) DESC, "
                        "r.record_id ASC LIMIT ? OFFSET ?",
                        [expr, *params, limit + 1, offset],
                    ).fetchall()
                    search_mode = "fts"
                except sqlite3.OperationalError as exc:  # pragma: no cover - FTS syntax edge
                    fts_error = str(exc)
                    rows = []
                    search_mode = "like"
            else:
                rows = []
                search_mode = "like"
            if search_mode == "like":
                like = f"%{self._escape_like(raw_query)}%"
                where_like = list(where) + [
                    "(r.title LIKE ? ESCAPE '\\' OR r.content_text LIKE ? ESCAPE '\\' "
                    "OR r.payload_json LIKE ? ESCAPE '\\')"
                ]
                rows = conn.execute(
                    "SELECT r.* FROM records r WHERE " + " AND ".join(where_like) +
                    " ORDER BY COALESCE(r.updated_at, r.created_at, r.imported_at) DESC, "
                    "r.record_id ASC LIMIT ? OFFSET ?",
                    [like, like, like, *params, limit + 1, offset],
                ).fetchall()
            # A bounded count (cap at 1000) keeps the query cost predictable.
            total = self._count_search(conn, raw_query, types, since, until, mode, expr)
        finally:
            conn.close()
        items = []
        for row in rows[:limit]:
            item = _summary_from_row(row)
            item["snippet"] = _snippet(row, raw_query)
            item["match"] = search_mode
            items.append(item)
        return {
            "query": raw_query,
            "mode": search_mode,
            "fts_error": fts_error,
            "items": items,
            "count": len(items),
            "total": total,
            "total_capped": total >= 1000,
            "limit": limit,
            "offset": offset,
            "has_more": len(rows) > limit,
        }

    def _count_search(
        self,
        conn: sqlite3.Connection,
        raw_query: str,
        types: Sequence[str],
        since: float | None,
        until: float | None,
        mode: str,
        expr: str | None,
    ) -> int:
        where = ["r.deleted_at IS NULL"]
        params: list[Any] = []
        if types:
            where.append("r.entity_type IN (" + ",".join("?" for _ in types) + ")")
            params.extend(types)
        if since is not None:
            where.append("COALESCE(r.created_at, r.imported_at) >= ?")
            params.append(float(since))
        if until is not None:
            where.append("COALESCE(r.created_at, r.imported_at) <= ?")
            params.append(float(until))
        try:
            if expr:
                sql = (
                    "SELECT COUNT(*) AS n FROM records r JOIN ("
                    " SELECT record_id FROM records_fts WHERE records_fts MATCH ?"
                    ") f ON f.record_id = r.record_id WHERE " + " AND ".join(where)
                )
                return int(conn.execute(sql, [expr, *params]).fetchone()["n"])
            like = f"%{self._escape_like(raw_query)}%"
            sql = (
                "SELECT COUNT(*) AS n FROM (SELECT 1 FROM records r WHERE " + " AND ".join(where) +
                " AND (r.title LIKE ? ESCAPE '\\' OR r.content_text LIKE ? ESCAPE '\\' "
                "OR r.payload_json LIKE ? ESCAPE '\\') LIMIT 1000)"
            )
            return int(conn.execute(sql, [like, like, like, *params]).fetchone()["n"])
        except sqlite3.OperationalError:  # pragma: no cover
            return 0

    def lineage(self, record_id: str, *, direction: str = "both", depth: int = 2) -> dict[str, Any] | None:
        """Walk lineage edges.  ``up`` follows ``belongs_to``-style parents
        (edge from child -> parent); ``down`` follows children; ``both`` does both."""
        depth = max(1, min(int(depth), MAX_LINEAGE_DEPTH))
        direction = (direction or "both").lower()
        if direction not in {"up", "down", "both", "ancestors", "descendants"}:
            raise DataPlatformError("direction must be up, down or both")
        want_up = direction in {"up", "both", "ancestors"}
        want_down = direction in {"down", "both", "descendants"}
        conn = self._ready_conn()
        try:
            root = conn.execute("SELECT * FROM records WHERE record_id = ?", (record_id,)).fetchone()
            if root is None or root["deleted_at"] is not None:
                return None
            nodes: dict[str, dict[str, Any]] = {}
            edges_seen: dict[int, dict[str, Any]] = {}
            frontier = {record_id}
            visited = {record_id}
            for _ in range(depth):
                next_frontier: set[str] = set()
                for current in sorted(frontier):
                    conditions = []
                    if want_up:
                        conditions.append(("from_record_id = ?", current))
                    if want_down:
                        conditions.append(("to_record_id = ?", current))
                    for cond, value in conditions:
                        for edge in conn.execute(
                            f"SELECT * FROM edges WHERE {cond} ORDER BY edge_id", (value,)
                        ):
                            edges_seen[int(edge["edge_id"])] = dict(edge)
                            other = (
                                edge["to_record_id"] if edge["from_record_id"] == current
                                else edge["from_record_id"]
                            )
                            if other not in visited:
                                visited.add(other)
                                next_frontier.add(other)
                if not next_frontier:
                    break
                frontier = next_frontier
            for rid in sorted(visited):
                row = conn.execute("SELECT * FROM records WHERE record_id = ?", (rid,)).fetchone()
                if row is None:
                    continue
                node = _summary_from_row(row)
                node["provenance"] = [
                    dict(ref) for ref in conn.execute(
                        "SELECT ref_type, ref, sha256, version, detail_json, created_at "
                        "FROM provenance_refs WHERE record_id = ? ORDER BY ref_id", (rid,)
                    )
                ]
                node["versions"] = [
                    {"version": v["version"], "sha256": v["sha256"], "recorded_at": iso_from_epoch(v["recorded_at"])}
                    for v in conn.execute(
                        "SELECT version, sha256, recorded_at FROM record_versions "
                        "WHERE record_id = ? ORDER BY version", (rid,)
                    )
                ]
                nodes[rid] = node
            edges = []
            for edge in edges_seen.values():
                edges.append({
                    "edge_id": edge["edge_id"],
                    "from": edge["from_record_id"],
                    "to": edge["to_record_id"],
                    "relation": edge["relation"],
                    "created_at": iso_from_epoch(edge["created_at"]),
                })
            edges.sort(key=lambda e: e["edge_id"])
            return {
                "root": record_id,
                "direction": direction,
                "depth": depth,
                "nodes": [nodes[rid] for rid in sorted(nodes)],
                "edges": edges,
                "dangling_endpoints": sorted(
                    {e["from"] for e in edges if e["from"] not in nodes}
                    | {e["to"] for e in edges if e["to"] not in nodes}
                ),
            }
        finally:
            conn.close()

    # -- counts / status --------------------------------------------------
    def counts(self) -> dict[str, Any]:
        if not self.db_path.exists():
            return {"records": 0, "edges": 0, "provenance": 0, "artifacts": 0, "by_entity": {}}
        conn = self._ready_conn()
        try:
            out: dict[str, Any] = {
                "records": int(conn.execute("SELECT COUNT(*) AS n FROM records WHERE deleted_at IS NULL").fetchone()["n"]),
                "edges": int(conn.execute("SELECT COUNT(*) AS n FROM edges").fetchone()["n"]),
                "provenance": int(conn.execute("SELECT COUNT(*) AS n FROM provenance_refs").fetchone()["n"]),
                "artifacts": int(conn.execute("SELECT COUNT(*) AS n FROM artifacts").fetchone()["n"]),
                "by_entity": {},
            }
            for row in conn.execute(
                "SELECT entity_type, COUNT(*) AS n FROM records WHERE deleted_at IS NULL GROUP BY entity_type"
            ):
                out["by_entity"][row["entity_type"]] = int(row["n"])
            return out
        finally:
            conn.close()

    def last_import(self) -> dict[str, Any] | None:
        if not self.db_path.exists():
            return None
        conn = self._ready_conn()
        try:
            row = conn.execute("SELECT * FROM import_batches ORDER BY imported_at DESC LIMIT 1").fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    # -- deletion / retention / scrubbing ---------------------------------
    def _delete_record_ids(self, conn: sqlite3.Connection, record_ids: Sequence[str]) -> dict[str, int]:
        ids = [str(rid) for rid in record_ids if str(rid)]
        deleted = {"records": 0, "edges": 0, "provenance": 0, "artifacts": 0, "versions": 0}
        if not ids:
            return deleted
        marks = ",".join("?" for _ in ids)
        deleted["edges"] = conn.execute(
            f"DELETE FROM edges WHERE from_record_id IN ({marks}) OR to_record_id IN ({marks})",
            [*ids, *ids],
        ).rowcount
        deleted["provenance"] = conn.execute(
            f"DELETE FROM provenance_refs WHERE record_id IN ({marks})", ids
        ).rowcount
        deleted["artifacts"] = conn.execute(
            f"DELETE FROM artifacts WHERE record_id IN ({marks})", ids
        ).rowcount
        deleted["versions"] = conn.execute(
            f"DELETE FROM record_versions WHERE record_id IN ({marks})", ids
        ).rowcount
        if self._table_exists(conn, "records_fts"):
            for rid in ids:
                conn.execute("DELETE FROM records_fts WHERE record_id = ?", (rid,))
        deleted["records"] = conn.execute(
            f"DELETE FROM records WHERE record_id IN ({marks})", ids
        ).rowcount
        return deleted

    def delete_records(self, record_ids: Sequence[str], *, reason: str = "manual") -> dict[str, Any]:
        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            deleted = self._delete_record_ids(conn, record_ids)
            conn.execute(
                "INSERT INTO retention_log(at, policy_json, dry_run, deleted_records, deleted_edges, "
                "deleted_provenance, deleted_artifacts, detail_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    now_ts(), canonical_json({"reason": reason, "explicit_ids": list(record_ids)[:200]}),
                    0, deleted["records"], deleted["edges"], deleted["provenance"],
                    deleted["artifacts"], canonical_json({"version": 1, "reason": reason}),
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return {"deleted": deleted, "record_ids": list(record_ids)[:200], "reason": reason}

    def apply_retention(
        self,
        policy: Mapping[str, int | None] | None = None,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Delete records whose age exceeds the per-entity retention policy."""
        active = dict(DEFAULT_RETENTION_DAYS if policy is None else policy)
        now = now_ts()
        selected: list[str] = []
        by_type: dict[str, list[str]] = {}
        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for entity_type, days in active.items():
                if entity_type not in ENTITY_TYPES:
                    raise DataPlatformError(f"unknown entity_type {entity_type!r}")
                if days is None:
                    continue
                cutoff = now - float(days) * 86400.0
                rows = conn.execute(
                    "SELECT record_id FROM records WHERE entity_type = ? AND deleted_at IS NULL "
                    "AND COALESCE(created_at, imported_at) < ? ORDER BY record_id",
                    (entity_type, cutoff),
                ).fetchall()
                ids = [row["record_id"] for row in rows]
                if ids:
                    by_type[entity_type] = ids
                    selected.extend(ids)
            if dry_run:
                deleted = {"records": 0, "edges": 0, "provenance": 0, "artifacts": 0, "versions": 0}
            else:
                deleted = self._delete_record_ids(conn, selected)
            conn.execute(
                "INSERT INTO retention_log(at, policy_json, dry_run, deleted_records, deleted_edges, "
                "deleted_provenance, deleted_artifacts, detail_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    now, canonical_json(active), 1 if dry_run else 0,
                    deleted["records"], deleted["edges"], deleted["provenance"], deleted["artifacts"],
                    canonical_json({"selected": selected[:500], "by_entity": {k: v[:100] for k, v in by_type.items()}}),
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return {
            "dry_run": dry_run,
            "policy": active,
            "selected_count": len(selected),
            "selected_ids": selected[:500],
            "by_entity": {k: len(v) for k, v in by_type.items()},
            "deleted": deleted,
        }

    def redact_existing(self, *, dry_run: bool = False, entity_types: Sequence[str] | None = None) -> dict[str, Any]:
        """Scrub secrets/PII already present in the projection."""
        types = list(entity_types or ENTITY_TYPES)
        for t in types:
            if t not in ENTITY_TYPES:
                raise DataPlatformError(f"unknown entity_type {t!r}")
        now = now_ts()
        scanned = 0
        redacted: list[dict[str, Any]] = []
        clean_records: list[tuple[sqlite3.Row, dict[str, Any], str, str, str, str]] = []
        conn = self._ready_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" for _ in types)
            rows = conn.execute(
                f"SELECT * FROM records WHERE deleted_at IS NULL AND entity_type IN ({marks}) "
                "ORDER BY record_id", types
            ).fetchall()
            for row in rows:
                scanned += 1
                payload = json.loads(row["payload_json"] or "{}")
                hits = scan_value(payload) + [
                    (f"content_text", f.rule) for f in scan_text(row["content_text"])
                ] + [(f"title", f.rule) for f in scan_text(row["title"])]
                if not hits:
                    continue
                clean_payload, _ = redact_record_payload(payload)
                clean_title = redact_text(row["title"])
                clean_text = redact_text(row["content_text"])
                clean_json = canonical_json(clean_payload)
                clean_sha = sha256_json({
                    "payload": clean_payload, "title": clean_title, "content_text": clean_text,
                })
                rules = sorted({rule for _path, rule in hits})
                redacted.append({
                    "record_id": row["record_id"],
                    "entity_type": row["entity_type"],
                    "rules": rules,
                    "fields": sorted({path for path, _rule in hits})[:20],
                    "before_sha256": row["sha256"],
                    "after_sha256": clean_sha,
                })
                if not dry_run:
                    clean_records.append((row, clean_payload, clean_json, clean_title, clean_text, clean_sha))
            if not dry_run:
                for row, _payload, clean_json, clean_title, clean_text, clean_sha in clean_records:
                    conn.execute(
                        "UPDATE records SET payload_json = ?, title = ?, content_text = ?, "
                        "sha256 = ?, redacted = 1, updated_at = ? WHERE record_id = ?",
                        (clean_json, clean_title, clean_text, clean_sha, now, row["record_id"]),
                    )
                    conn.execute(
                        "UPDATE record_versions SET payload_json = ?, title = ?, content_text = ?, "
                        "sha256 = ? WHERE record_id = ? AND version = ?",
                        (clean_json, clean_title, clean_text, clean_sha, row["record_id"], row["version"]),
                    )
                    updated = conn.execute(
                        "SELECT * FROM records WHERE record_id = ?", (row["record_id"],)
                    ).fetchone()
                    self._fts_sync(conn, updated)
                for item in redacted:
                    conn.execute(
                        "INSERT INTO redaction_log(at, mode, target, rule, before_sha256, "
                        "after_sha256, dry_run, detail_json) VALUES (?,?,?,?,?,?,?,?)",
                        (
                            now, "scrub", item["record_id"], ",".join(item["rules"]),
                            item["before_sha256"], item["after_sha256"], 0,
                            canonical_json({"fields": item["fields"]}),
                        ),
                    )
            else:
                for item in redacted:
                    conn.execute(
                        "INSERT INTO redaction_log(at, mode, target, rule, before_sha256, "
                        "after_sha256, dry_run, detail_json) VALUES (?,?,?,?,?,?,?,?)",
                        (
                            now, "scrub_dry_run", item["record_id"], ",".join(item["rules"]),
                            item["before_sha256"], item["after_sha256"], 1,
                            canonical_json({"fields": item["fields"]}),
                        ),
                    )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return {
            "dry_run": dry_run,
            "scanned": scanned,
            "redacted_count": len(redacted),
            "records": redacted[:200],
        }

    # -- export / import --------------------------------------------------
    def export_bundle(
        self,
        *,
        entity_types: Sequence[str] | None = None,
        since: float | None = None,
        until: float | None = None,
        limit: int = MAX_EXPORT_RECORDS,
        redact: bool = True,
        include_versions: bool = True,
    ) -> dict[str, Any]:
        """Export a self-contained JSON bundle.  Always verifies redaction."""
        types = [t for t in (entity_types or []) if t]
        for t in types:
            if t not in ENTITY_TYPES:
                raise DataPlatformError(f"unknown entity_type {t!r}")
        limit = max(1, min(int(limit), MAX_EXPORT_RECORDS))
        where = ["deleted_at IS NULL"]
        params: list[Any] = []
        if types:
            where.append("entity_type IN (" + ",".join("?" for _ in types) + ")")
            params.extend(types)
        if since is not None:
            where.append("COALESCE(created_at, imported_at) >= ?")
            params.append(float(since))
        if until is not None:
            where.append("COALESCE(created_at, imported_at) <= ?")
            params.append(float(until))
        conn = self._ready_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM records WHERE " + " AND ".join(where) +
                " ORDER BY entity_type, canonical_id LIMIT ?", [*params, limit]
            ).fetchall()
            records: list[dict[str, Any]] = []
            for row in rows:
                payload = json.loads(row["payload_json"] or "{}")
                title = row["title"] or ""
                content_text = row["content_text"] or ""
                if redact:
                    payload, _ = redact_record_payload(payload)
                    title = redact_text(title)
                    content_text = redact_text(content_text)
                records.append({
                    "record_id": row["record_id"],
                    "entity_type": row["entity_type"],
                    "canonical_id": row["canonical_id"],
                    "source_system": row["source_system"],
                    "source_ref": row["source_ref"],
                    "source_version": row["source_version"],
                    "title": title,
                    "content_text": content_text,
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "version": row["version"],
                    "sha256": row["sha256"],
                    "redacted": bool(row["redacted"]),
                    "payload": payload,
                })
            ids = [r["record_id"] for r in records]
            edges: list[dict[str, Any]] = []
            provenance: list[dict[str, Any]] = []
            versions: list[dict[str, Any]] = []
            if ids:
                marks = ",".join("?" for _ in ids)
                for edge in conn.execute(
                    f"SELECT * FROM edges WHERE from_record_id IN ({marks}) AND to_record_id IN ({marks}) "
                    "ORDER BY edge_id", [*ids, *ids]
                ):
                    edges.append({
                        "from": edge["from_record_id"], "to": edge["to_record_id"],
                        "relation": edge["relation"], "created_at": edge["created_at"],
                    })
                for ref in conn.execute(
                    f"SELECT * FROM provenance_refs WHERE record_id IN ({marks}) ORDER BY ref_id", ids
                ):
                    provenance.append({
                        "record_id": ref["record_id"], "ref_type": ref["ref_type"],
                        "ref": ref["ref"], "sha256": ref["sha256"], "version": ref["version"],
                        "detail": json.loads(ref["detail_json"] or "{}"),
                    })
                if include_versions:
                    for ver in conn.execute(
                        f"SELECT * FROM record_versions WHERE record_id IN ({marks}) "
                        "ORDER BY record_id, version", ids
                    ):
                        ver_payload = json.loads(ver["payload_json"] or "{}")
                        ver_title = ver["title"] or ""
                        ver_text = ver["content_text"] or ""
                        if redact:
                            ver_payload, _ = redact_record_payload(ver_payload)
                            ver_title = redact_text(ver_title)
                            ver_text = redact_text(ver_text)
                        versions.append({
                            "record_id": ver["record_id"], "version": ver["version"],
                            "sha256": ver["sha256"], "title": ver_title,
                            "content_text": ver_text,
                            "payload": ver_payload,
                            "recorded_at": ver["recorded_at"],
                        })
            artifacts: list[dict[str, Any]] = []
            for art in conn.execute("SELECT * FROM artifacts ORDER BY artifact_id"):
                if art["record_id"] and art["record_id"] not in ids:
                    continue
                artifacts.append({
                    "artifact_id": art["artifact_id"], "record_id": art["record_id"],
                    "job_id": art["job_id"], "flow_id": art["flow_id"], "kind": art["kind"],
                    "purpose": art["purpose"], "path": art["path"],
                    "relative_path": art["relative_path"], "byte_size": art["byte_size"],
                    "sha256": art["sha256"], "media_type": art["media_type"],
                    "state": art["state"], "created_at": art["created_at"],
                })
        finally:
            conn.close()
        if redact:
            self._assert_export_clean(records, versions)
        body = {"records": records, "edges": edges, "provenance": provenance,
                "artifacts": artifacts, "versions": versions}
        bundle = {
            "format": EXPORT_FORMAT,
            "schema_version": DATA_PLATFORM_SCHEMA_VERSION,
            "exported_at": now_iso(),
            "source_workspace": str(self.workspace),
            "redaction": "applied" if redact else "none",
            "counts": {
                "records": len(records), "edges": len(edges),
                "provenance": len(provenance), "artifacts": len(artifacts),
                "versions": len(versions),
            },
            "records": records,
            "edges": edges,
            "provenance": provenance,
            "artifacts": artifacts,
            "versions": versions,
        }
        bundle["bundle_sha256"] = sha256_json(body)
        return bundle

    def _assert_export_clean(
        self,
        records: Sequence[Mapping[str, Any]],
        versions: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        problems: list[dict[str, Any]] = []
        for section, rows in (("record", records), ("version", versions)):
            for record in rows:
                hits = scan_value(record.get("payload") or {})
                hits += [("content_text", f.rule) for f in scan_text(record.get("content_text"))]
                hits += [("title", f.rule) for f in scan_text(record.get("title"))]
                if hits:
                    problems.append({
                        "record_id": record.get("record_id"), "section": section,
                        "rules": sorted({r for _p, r in hits})[:10],
                    })
        if problems:
            raise RedactionVerificationError(
                f"export still contains sensitive patterns in {len(problems)} record/version row(s): "
                + ", ".join(str(p["record_id"]) for p in problems[:5])
            )


def _summary_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "record_id": row["record_id"],
        "entity_type": row["entity_type"],
        "canonical_id": row["canonical_id"],
        "title": row["title"] or "",
        "status": row["status"] or "",
        "source_system": row["source_system"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "created_at_iso": iso_from_epoch(row["created_at"]),
        "updated_at_iso": iso_from_epoch(row["updated_at"]),
        "redacted": bool(row["redacted"]),
        "version": int(row["version"] or 1),
    }


def _snippet(row: Mapping[str, Any], query: str, width: int = 180) -> str:
    text = " ".join(
        part for part in (row["title"] or "", row["content_text"] or "", row["payload_json"] or "")
        if part
    )
    lowered = text.lower()
    index = lowered.find(query.lower()) if query else -1
    if index < 0:
        return text[:width]
    start = max(0, index - width // 3)
    end = min(len(text), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end] + suffix


__all__ = [
    "DataPlatformError",
    "DataStore",
    "MIGRATIONS",
    "RedactionVerificationError",
    "SchemaVersionError",
    "DEFAULT_BACKUP_SUBDIR",
    "DEFAULT_RELATIVE_DB",
]
