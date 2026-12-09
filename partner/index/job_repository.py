"""Authoritative job queue backed by SQLite."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping

from .runtime_storage import workspace_dir
from .sqlite_base import get_connection


SCHEMA_VERSION = 3

SCHEMA_BASE_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id              TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL,
    title               TEXT,
    request             TEXT,
    route               TEXT,
    channel             TEXT,
    sender_id           TEXT,
    sender_name         TEXT,
    persona_hint        TEXT,
    origin_instance     TEXT,
    assigned_instance   TEXT,
    intake_instance_id  TEXT,
    message_id          TEXT,
    root_event_id       TEXT,
    event_catalog_version TEXT,
    flow_id             TEXT,
    flow_type           TEXT,
    current_event_id    TEXT,
    intent_contract_path TEXT,
    intent_contract_json TEXT,
    intent_model_calls  INTEGER NOT NULL DEFAULT 0,
    report_policy       TEXT,
    error               TEXT,
    priority            INTEGER NOT NULL DEFAULT 100,
    status              TEXT NOT NULL DEFAULT 'queued',
    revision            INTEGER NOT NULL DEFAULT 0,
    lease_owner         TEXT,
    lease_expiry        REAL,
    fencing_token       INTEGER NOT NULL DEFAULT 0,
    cancel_requested    INTEGER NOT NULL DEFAULT 0,
    next_run_at         REAL NOT NULL DEFAULT 0,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL,
    started_at          REAL,
    finished_at         REAL,
    ready_event_ids_json TEXT,
    completed_event_ids_json TEXT,
    suspended_flows_json TEXT,
    attachments_json    TEXT,
    metadata_json       TEXT,
    request_id          TEXT,
    request_fingerprint TEXT,
    run_mode            TEXT NOT NULL DEFAULT 'normal',
    benchmark_run_id    TEXT,
    benchmark_protocol_id TEXT,
    benchmark_arm_id    TEXT,
    checkpoint_policy_ref TEXT,
    evaluation_visibility TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status_next
    ON jobs(status, next_run_at, priority);
CREATE INDEX IF NOT EXISTS idx_jobs_project
    ON jobs(project_id, status);
CREATE INDEX IF NOT EXISTS idx_jobs_assigned_instance
    ON jobs(assigned_instance, status);
CREATE INDEX IF NOT EXISTS idx_jobs_lease_expiry
    ON jobs(lease_owner, lease_expiry);
CREATE INDEX IF NOT EXISTS idx_jobs_updated
    ON jobs(updated_at);
CREATE TABLE IF NOT EXISTS job_history (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          TEXT NOT NULL,
    at              REAL NOT NULL,
    actor           TEXT,
    kind            TEXT NOT NULL,
    from_status     TEXT,
    to_status       TEXT,
    fencing_token   INTEGER,
    detail_json     TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_history_job
    ON job_history(job_id, seq);

CREATE TABLE IF NOT EXISTS outbox (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          TEXT NOT NULL,
    path            TEXT NOT NULL,
    body            TEXT NOT NULL,
    enqueued_at     REAL NOT NULL,
    delivered       INTEGER NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_pending
    ON outbox(delivered, seq);

CREATE TABLE IF NOT EXISTS ready_jobs (
    job_id          TEXT PRIMARY KEY,
    next_run_at     REAL NOT NULL,
    priority        INTEGER NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
);
CREATE INDEX IF NOT EXISTS idx_ready_jobs_order
    ON ready_jobs(next_run_at, priority);
"""

# Extension indexes — depend on columns added by _migrate.  Created
# AFTER migration in _ensure_schema so they never reference a missing
# column on an old DB.
SCHEMA_EXTENSION_INDEXES_SQL = """CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_request_id
    ON jobs(request_id) WHERE request_id IS NOT NULL AND request_id != '';

"""

SCHEMA_SQL = SCHEMA_BASE_SQL  # backwards compat: SCHEMA_SQL points at the base.


def _now() -> float:
    return time.time()


_INIT_CACHE: dict[str, "JobRepository"] = {}


def init(project_root):
    from .runtime_storage import _check_native, workspace_dir
    legacy = Path(project_root) / "jobs.db"
    if legacy.exists():
        # (2026-10-27 问题84c-4) 空库残留（单元测试/中断写入留下的 0 表
        # jobs.db）会让 init 走 legacy 分支，随后 _check_native 在 9p/drvfs
        # 挂载（/mnt/e）上直接抛错 → 消息派发全部失败（84o/84p 实证）。
        # 空库无数据价值：删除并回退到 Linux 原生 runtime 目录；只有真正
        # 含 schema 表的库才走 legacy + 9p 检查。
        try:
            conn = sqlite3.connect(str(legacy))
            try:
                cur = conn.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 1")
                has_table = cur.fetchone() is not None
            finally:
                conn.close()
        except Exception:
            has_table = False
        if not has_table:
            try:
                legacy.unlink()
            except OSError:
                pass
            ws_dir = workspace_dir(project_root)
            db_path = ws_dir / "jobs.db"
        else:
            _check_native(legacy.parent)
            db_path = legacy
    else:
        ws_dir = workspace_dir(project_root)
        db_path = ws_dir / "jobs.db"
    cached = _INIT_CACHE.get(str(db_path))
    if cached is not None:
        return cached
    repo = JobRepository(db_path, project_root=Path(project_root))
    repo._ensure_schema()
    _INIT_CACHE[str(db_path)] = repo
    return repo


def connect_existing(project_root):
    ws_dir = workspace_dir(project_root)
    db_path = ws_dir / "jobs.db"
    return JobRepository(db_path, project_root=Path(project_root))


class JobRepository:
    def __init__(self, db_path, project_root=None):
        self.db_path = Path(db_path)
        self.project_root = Path(project_root).resolve() if project_root is not None else None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._schema_ready = False

    def _ensure_schema(self):
        if self._schema_ready:
            return
        conn = get_connection(self.db_path)
        # Phase 1: base tables (or the minimum metadata table for legacy DBs).
        existing_jobs = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
        if existing_jobs:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_meta "
                         "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # Phase 2: column migration before any dependent index exists.
            self._migrate(conn)
        conn.executescript(SCHEMA_SQL)
        self._migrate(conn)
        # Phase 3: indexes that depend on migrated columns.
        conn.executescript(SCHEMA_EXTENSION_INDEXES_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key, value) VALUES (?, ?)",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        if self.project_root is not None:
            from .runtime_storage import workspace_incarnation
            identity = workspace_incarnation(self.project_root)
            previous = conn.execute(
                "SELECT value FROM schema_meta WHERE key='workspace_identity'").fetchone()
            changed = previous is not None and previous["value"] != identity
            explicit_legacy_db = self.db_path.resolve() == (self.project_root / 'jobs.db').resolve()
            ephemeral_legacy = (previous is None and not explicit_legacy_db and
                                str(self.project_root).startswith(('/tmp/', '/var/tmp/')))
            if changed or ephemeral_legacy:
                # The native DB outlived a workspace that was deleted and
                # recreated at the same path. Its queue belongs to the former
                # incarnation and must never leak into the new workspace.
                for table in ("ready_jobs", "job_history", "outbox", "jobs"):
                    conn.execute(f"DELETE FROM {table}")
                conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('job_history','outbox')")
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('workspace_identity',?)",
                (identity,))
        self._schema_ready = True
        # Phase 4: verification is available via _verify_schema for startup audits.

    def _verify_schema(self):
        """Verify the columns and indexes needed by queue and idempotency."""
        self._ensure_schema()
        conn = get_connection(self.db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(jobs)")}
        missing = {"request_id", "request_fingerprint", "lease_owner"} - cols
        if missing or "idx_jobs_request_id" not in indexes:
            raise RuntimeError(f"incomplete jobs schema: missing={sorted(missing)}")
        return True

    def _migrate(self, conn):
        existing = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        cols = [
            ("route", "TEXT"), ("event_catalog_version", "TEXT"),
            ("intent_contract_path", "TEXT"), ("intent_contract_json", "TEXT"),
            ("intent_model_calls", "INTEGER NOT NULL DEFAULT 0"),
            ("report_policy", "TEXT"), ("ready_event_ids_json", "TEXT"),
            ("completed_event_ids_json", "TEXT"), ("suspended_flows_json", "TEXT"),
            ("attachments_json", "TEXT"), ("metadata_json", "TEXT"),
            ("message_id", "TEXT"), ("started_at", "REAL"), ("finished_at", "REAL"),
            ("root_event_id", "TEXT"), ("current_event_id", "TEXT"),
            ("persona_hint", "TEXT"), ("sender_name", "TEXT"),
            ("flow_id", "TEXT"), ("flow_type", "TEXT"),
            ("title", "TEXT"), ("flow_version", "TEXT"), ("error", "TEXT"),
            ("priority", "INTEGER NOT NULL DEFAULT 100"),
            ("lease_owner", "TEXT"), ("lease_expiry", "REAL"),
            ("origin_instance", "TEXT"), ("assigned_instance", "TEXT"),
            ("intake_instance_id", "TEXT"), ("sender_id", "TEXT"),
            ("request_id", "TEXT"), ("request_fingerprint", "TEXT"),
            ("run_mode", "TEXT NOT NULL DEFAULT 'normal'"),
            ("benchmark_run_id", "TEXT"), ("benchmark_protocol_id", "TEXT"),
            ("benchmark_arm_id", "TEXT"), ("checkpoint_policy_ref", "TEXT"),
            ("evaluation_visibility", "TEXT"),
        ]
        for col, decl in cols:
            if col in existing:
                continue
            try:
                conn.execute("ALTER TABLE jobs ADD COLUMN " + col + " " + decl)
            except Exception as exc:
                # Migration must propagate failures so callers don't silently
                # mark the schema as ready and then race on missing columns.
                raise RuntimeError(
                    f"job_repository _migrate failed adding column {col!r}: {exc}"
                )
        # Idempotency index.  Only created AFTER the columns above exist; this
        # is the fix for Audit #1 (newly-created DB used to fail because the
        # inline CREATE INDEX ran before the new columns were in the schema).
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_request_id "
                     "ON jobs(request_id) WHERE request_id IS NOT NULL AND request_id != ''")
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

    def _record_to_row(self, record):
        def _ts(v, *, default_now=True):
            if v is None or v == "":
                return _now() if default_now else None
            if isinstance(v, (int, float)):
                return float(v)
            try:
                from datetime import datetime
                text = str(v)
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                return datetime.fromisoformat(text).timestamp()
            except Exception:
                return _now() if default_now else None

        def _js(v):
            if v is None:
                return None
            try:
                return json.dumps(v, ensure_ascii=False, sort_keys=True)
            except Exception:
                return None

        def _str(v):
            if v is None:
                return None
            if isinstance(v, (dict, list)):
                return json.dumps(v, ensure_ascii=False, sort_keys=True)
            return str(v)

        status = record.get("status", "queued")
        updated_at = _ts(record.get("updated_at"))
        started_at = _ts(record.get("started_at"), default_now=False)
        finished_at = _ts(record.get("finished_at"), default_now=False)
        if status in {"completed", "failed", "cancelled"} and (
                finished_at is None or finished_at < updated_at):
            finished_at = updated_at

        return (
            record.get("job_id", ""),
            record.get("project_id", ""),
            _str(record.get("title")),
            record.get("request"),
            record.get("route"),
            record.get("channel"),
            record.get("sender_id"),
            record.get("sender_name"),
            record.get("persona_hint"),
            record.get("origin_instance"),
            record.get("assigned_instance"),
            record.get("intake_instance_id"),
            record.get("message_id"),
            record.get("root_event_id"),
            record.get("event_catalog_version"),
            record.get("flow_id"),
            record.get("flow_type"),
            record.get("current_event_id"),
            record.get("intent_contract_path"),
            _js(record.get("intent_contract")),
            int(record.get("intent_model_calls") or 0),
            record.get("report_policy"),
            record.get("error"),
            int(record.get("priority") or 100),
            status,
            int(record.get("revision") or 0),
            int(record.get("fencing_token") or 0),
            1 if record.get("cancel_requested") else 0,
            float(record.get("next_run_at") or updated_at),
            _ts(record.get("created_at")),
            updated_at,
            started_at,
            finished_at,
            _js(record.get("ready_event_ids")),
            _js(record.get("completed_event_ids")),
            _js(record.get("suspended_flows")),
            _js(record.get("attachments")),
            _js(record.get("metadata")),
            record.get("run_mode") or "normal",
            record.get("benchmark_run_id"),
            record.get("benchmark_protocol_id"),
            record.get("benchmark_arm_id"),
            record.get("checkpoint_policy_ref"),
            record.get("evaluation_visibility"),
        )

    def upsert_from_record(self, record, actor="ApplicationService._save", *, owner=None, fencing_token=None, projection_path=None):
        self._ensure_schema()
        record = dict(record)
        job_id = str(record.get("job_id") or "")
        if not job_id:
            return
        row = self._record_to_row(record)
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT status, fencing_token, lease_owner, lease_expiry, cancel_requested FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if owner is not None and (not existing or existing['lease_owner'] != owner
                    or existing['fencing_token'] != fencing_token
                    or (existing['lease_expiry'] or 0) <= _now()
                    or (existing['cancel_requested'] and record.get('status') != 'cancelled')):
                raise RuntimeError('lease ownership lost; checkpoint rejected')

            conn.execute(
                """INSERT INTO jobs
                (job_id, project_id, title, request, route, channel, sender_id,
                 sender_name, persona_hint, origin_instance, assigned_instance,
                 intake_instance_id, message_id, root_event_id,
                 event_catalog_version, flow_id, flow_type, current_event_id,
                 intent_contract_path, intent_contract_json, intent_model_calls,
                 report_policy, error, priority, status, revision, fencing_token,
                 cancel_requested, next_run_at, created_at, updated_at,
                 started_at, finished_at, ready_event_ids_json,
                 completed_event_ids_json, suspended_flows_json,
                 attachments_json, metadata_json, run_mode, benchmark_run_id,
                 benchmark_protocol_id, benchmark_arm_id, checkpoint_policy_ref,
                 evaluation_visibility)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                    project_id = excluded.project_id,
                    title = excluded.title,
                    request = excluded.request,
                    route = excluded.route,
                    channel = excluded.channel,
                    sender_id = excluded.sender_id,
                    sender_name = excluded.sender_name,
                    persona_hint = excluded.persona_hint,
                    origin_instance = excluded.origin_instance,
                    assigned_instance = excluded.assigned_instance,
                    intake_instance_id = excluded.intake_instance_id,
                    message_id = excluded.message_id,
                    root_event_id = excluded.root_event_id,
                    event_catalog_version = excluded.event_catalog_version,
                    flow_id = excluded.flow_id,
                    flow_type = excluded.flow_type,
                    current_event_id = excluded.current_event_id,
                    intent_contract_path = excluded.intent_contract_path,
                    intent_contract_json = excluded.intent_contract_json,
                    intent_model_calls = excluded.intent_model_calls,
                    report_policy = excluded.report_policy,
                    error = excluded.error,
                    priority = COALESCE(jobs.priority, 100),
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    started_at = COALESCE(jobs.started_at, excluded.started_at),
                    finished_at = CASE
                        WHEN excluded.status IN ('completed', 'failed', 'cancelled')
                        THEN COALESCE(excluded.finished_at, excluded.updated_at)
                        ELSE jobs.finished_at
                    END,
                    ready_event_ids_json = excluded.ready_event_ids_json,
                    completed_event_ids_json = excluded.completed_event_ids_json,
                    suspended_flows_json = excluded.suspended_flows_json,
                    attachments_json = excluded.attachments_json,
                    metadata_json = excluded.metadata_json,
                    run_mode = excluded.run_mode,
                    benchmark_run_id = excluded.benchmark_run_id,
                    benchmark_protocol_id = excluded.benchmark_protocol_id,
                    benchmark_arm_id = excluded.benchmark_arm_id,
                    checkpoint_policy_ref = excluded.checkpoint_policy_ref,
                    evaluation_visibility = excluded.evaluation_visibility""",
                row,
            )
            from_status = existing["status"] if existing else None
            to_status = row[24]
            if existing is None or existing["status"] != to_status:
                conn.execute(
                    """INSERT INTO job_history
                    (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (job_id, time.time(), actor,
                     "save" if existing else "create",
                     from_status, to_status,
                     existing["fencing_token"] if existing else 0,
                     json.dumps({"event": "ApplicationService._save"})),
                )
            if to_status == "queued":
                conn.execute(
                    """INSERT INTO ready_jobs(job_id, next_run_at, priority)
                    VALUES (?, ?, ?)
                    ON CONFLICT(job_id) DO UPDATE SET
                        next_run_at = excluded.next_run_at,
                        priority = excluded.priority""",
                    (job_id, row[29], row[23]),
                )
            else:
                conn.execute(
                    "DELETE FROM ready_jobs WHERE job_id = ?",
                    (job_id,),
                )

            if projection_path:
                conn.execute("INSERT INTO outbox(job_id,path,body,enqueued_at) VALUES (?,?,?,?)",
                             (job_id, str(projection_path), json.dumps(record, ensure_ascii=False), _now()))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def submit(self, *, project_id, request, title="", channel="", sender_id="",
               sender_name="", persona_hint="", origin_instance="",
               assigned_instance="", intake_instance_id="", priority=100,
               flow_type="", flow_version="", metadata=None):
        self._ensure_schema()
        job_id = "job_" + uuid.uuid4().hex[:16]
        now = _now()
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN")
            conn.execute(
                """INSERT INTO jobs
                (job_id, project_id, title, request, channel, sender_id, sender_name,
                 persona_hint, origin_instance, assigned_instance, intake_instance_id,
                 priority, status, flow_type, flow_version, revision, fencing_token,
                 cancel_requested, next_run_at, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        'queued', ?, ?, 0, 0, 0, ?, ?, ?, ?)""",
                (
                    job_id, project_id, title, request, channel, sender_id, sender_name,
                    persona_hint, origin_instance, assigned_instance, intake_instance_id,
                    priority, flow_type, flow_version, now, now, now,
                    json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
            conn.execute(
                "INSERT INTO ready_jobs(job_id, next_run_at, priority) VALUES (?, ?, ?)",
                (job_id, now, priority),
            )
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, ?, NULL, 'queued', 0, ?)""",
                (job_id, now, "JobRepository.submit", "submit", "{}"),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return job_id

    def claim_next(self, *, owner, instance_id="", now=None, statuses=("queued",)):
        self._ensure_schema()
        now = now if now is not None else _now()
        statuses = tuple(statuses)
        if not statuses:
            return None
        placeholders = ",".join("?" for _ in statuses)
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"""SELECT job_id, fencing_token
                FROM jobs
                WHERE status IN ({placeholders})
                  AND cancel_requested = 0
                  AND next_run_at <= ?
                  AND (lease_owner IS NULL OR lease_expiry IS NULL OR lease_expiry < ?)
                ORDER BY priority ASC, next_run_at ASC, created_at ASC
                LIMIT 1""",
                (*statuses, now, now),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            new_token = int(row["fencing_token"]) + 1
            conn.execute(
                """UPDATE jobs
                SET status = 'running',
                    lease_owner = ?, lease_expiry = ?, fencing_token = ?,
                    updated_at = ?, started_at = COALESCE(started_at, ?)
                WHERE job_id = ?""",
                (owner, now + 60.0, new_token, now, now, row["job_id"]),
            )
            conn.execute("DELETE FROM ready_jobs WHERE job_id = ?", (row["job_id"],))
            from_status = conn.execute(
                "SELECT status FROM jobs WHERE job_id = ?", (row["job_id"],)
            ).fetchone()["status"]
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, ?, ?, 'running', ?, ?)""",
                (row["job_id"], now, owner, "claim", from_status, new_token,
                 json.dumps({"instance_id": instance_id}, sort_keys=True)),
            )
            job = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (row["job_id"],)
            ).fetchone()
            conn.execute("COMMIT")
            return dict(job) if job else None
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def is_ready(self, job_id: str) -> bool:
        """Return whether the scheduling index currently contains ``job_id``."""
        self._ensure_schema()
        row = get_connection(self.db_path).execute(
            "SELECT 1 FROM ready_jobs WHERE job_id = ? LIMIT 1", (str(job_id),)
        ).fetchone()
        return row is not None

    def claim_job(self, job_id, *, owner, instance_id="", now=None,
                  statuses=("queued", "dispatched", "running")):
        """Atomically claim a SPECIFIC job_id.

        Unlike claim_next() which claims the next runnable job in
        priority order, this claims exactly job_id.  Returns the full
        updated row (with new fencing_token and lease) on success, or
        None if the job does not exist, is not runnable, or is already
        leased to another worker with an unexpired lease.
        """
        self._ensure_schema()
        now = now if now is not None else _now()
        statuses = tuple(statuses)
        if not statuses:
            return None
        placeholders = ",".join("?" for _ in statuses)
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"""SELECT job_id, fencing_token, status
                FROM jobs
                WHERE job_id = ?
                  AND status IN ({placeholders})
                  AND cancel_requested = 0
                  AND (lease_owner IS NULL OR lease_expiry IS NULL OR lease_expiry < ?)""",
                (job_id, *statuses, now),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            new_token = int(row["fencing_token"]) + 1
            conn.execute(
                """UPDATE jobs SET status = 'running',
                    lease_owner = ?, lease_expiry = ?, fencing_token = ?,
                    updated_at = ?, started_at = COALESCE(started_at, ?)
                WHERE job_id = ?""",
                (owner, now + 60.0, new_token, now, now, job_id),
            )
            conn.execute("DELETE FROM ready_jobs WHERE job_id = ?", (job_id,))
            from_status = row["status"]
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, 'claim', ?, 'running', ?, ?)""",
                (job_id, now, owner, from_status, new_token,
                 json.dumps({"instance_id": instance_id}, sort_keys=True)),
            )
            job = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            conn.execute("COMMIT")
            return dict(job) if job else None
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def request_cancel(self, job_id, *, actor="system"):
        self._ensure_schema()
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT status, fencing_token, flow_id FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return False
            now = _now()
            conn.execute(
                """UPDATE jobs SET cancel_requested = 1, updated_at = ?,
                status = CASE WHEN status IN ('completed','failed','cancelled')
                              THEN status ELSE 'cancelled' END
                WHERE job_id = ?""",
                (now, job_id),
            )
            conn.execute("DELETE FROM ready_jobs WHERE job_id = ?", (job_id,))
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, 'request_cancel', ?, 'cancelled', ?, '{}')""",
                (job_id, now, actor, row["status"], row["fencing_token"]),
            )
            conn.execute("COMMIT")
            # (2026-10-25) 双存储一致性 + 级联终态化：worker 从 JSON job 文件
            # 读状态（不读 SQLite），取消信号必须同步到 JSON，否则已持有锁的
            # worker 感知不到取消，会把 flow 跑完继续发消息（幽灵刷屏根因）。
            # 同时级联终态化关联 flow，双重保险。
            if self.project_root is not None:
                jobs_json = self.project_root / "state/application/jobs" / f"{job_id}.json"
                try:
                    if jobs_json.is_file():
                        jdata = json.loads(jobs_json.read_text(encoding="utf-8"))
                        jdata["cancel_requested"] = 1
                        if jdata.get("status") not in ("completed", "failed", "cancelled"):
                            jdata["status"] = "cancelled"
                        jobs_json.write_text(
                            json.dumps(jdata, ensure_ascii=False, indent=2),
                            encoding="utf-8")
                        # (task graph step 3) The JSON file above is written by
                        # the API process, outside the worker's _save_job hook;
                        # mirror the terminal status into the durable task graph.
                        try:
                            from partner.orchestration.job_bridge import JobTaskBridge
                            JobTaskBridge(self.project_root).sync_terminal(jdata)
                        except Exception:
                            pass
                except (OSError, ValueError):
                    pass
                flow_id = row["flow_id"] if "flow_id" in row.keys() else None
                if flow_id:
                    flow_json = self.project_root / "state/event_flows" / f"{flow_id}.json"
                    try:
                        if flow_json.is_file():
                            fdata = json.loads(flow_json.read_text(encoding="utf-8"))
                            if fdata.get("status") not in ("completed", "failed", "cancelled"):
                                fdata["status"] = "cancelled"
                                fdata["cancel_reason"] = "cascade_from_job_cancel"
                            flow_json.write_text(
                                json.dumps(fdata, ensure_ascii=False, indent=2),
                                encoding="utf-8")
                    except (OSError, ValueError):
                        pass
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def release_owned(self, job_id, *, owner, fencing_token):
        conn = get_connection(self.db_path)
        conn.execute("UPDATE jobs SET lease_owner=NULL, lease_expiry=NULL WHERE job_id=? AND lease_owner=? AND fencing_token=?",
                     (job_id, owner, fencing_token))

    def renew_lease(self, job_id, *, owner, fencing_token, extend_seconds=60.0):
        self._ensure_schema()
        now = _now()
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN")
            cur = conn.execute(
                """UPDATE jobs SET lease_expiry = ?, updated_at = ?
                WHERE job_id = ? AND lease_owner = ? AND fencing_token = ?
                  AND cancel_requested = 0""",
                (now + extend_seconds, now, job_id, owner, fencing_token),
            )
            conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def finalize(self, job_id, *, owner, fencing_token, final_status,
                 detail=None):
        self._ensure_schema()
        if final_status not in {"completed", "failed", "cancelled"}:
            raise ValueError(f"invalid final status {final_status!r}")
        now = _now()
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN")
            cur = conn.execute(
                """UPDATE jobs SET status = ?, finished_at = ?, updated_at = ?,
                lease_owner = NULL, lease_expiry = NULL
                WHERE job_id = ? AND lease_owner = ? AND fencing_token = ?
                  AND status NOT IN ('completed','failed','cancelled')""",
                (final_status, now, now, job_id, owner, fencing_token),
            )
            if cur.rowcount == 0:
                conn.execute("COMMIT")
                return False
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, 'finalize', 'running', ?, ?, ?)""",
                (job_id, now, owner, final_status, fencing_token,
                 json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def schedule(self, job_id, *, next_run_at):
        """Re-queue a job for a later run.

        Sprint 37: this must never revive a cancelled job.  ``claim_next``
        filters ``cancel_requested = 0``, so a row rewritten to ``queued`` after
        cancellation would either be invisible (stuck) or, once the flag was
        cleared, re-dispatched -- silently undoing a cancellation.  Only a live,
        non-terminal row may be rescheduled.  Returns True when it was.
        """
        self._ensure_schema()
        now = _now()
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN")
            cur = conn.execute(
                """UPDATE jobs SET status = 'queued', next_run_at = ?,
                lease_owner = NULL, lease_expiry = NULL, updated_at = ?
                WHERE job_id = ?
                  AND cancel_requested = 0
                  AND status NOT IN ('completed', 'failed', 'cancelled')""",
                (next_run_at, now, job_id),
            )
            if cur.rowcount == 0:
                conn.execute("COMMIT")
                return False
            conn.execute(
                "INSERT OR REPLACE INTO ready_jobs(job_id, next_run_at, priority) VALUES (?, ?, 100)",
                (job_id, next_run_at),
            )
            conn.execute(
                """INSERT INTO job_history
                (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
                VALUES (?, ?, ?, 'schedule', 'running', 'queued', 0, '{}')""",
                (job_id, now, "JobRepository.schedule"),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def get(self, job_id):
        self._ensure_schema()
        row = get_connection(self.db_path).execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_record(self, job_id):
        row = self.get(job_id)
        if row is None:
            return None
        return _row_to_record(row)

    def history(self, job_id):
        self._ensure_schema()
        rows = get_connection(self.db_path).execute(
            """SELECT seq, job_id, at, actor, kind, from_status, to_status,
            fencing_token, detail_json
            FROM job_history WHERE job_id = ? ORDER BY seq""",
            (job_id,),
        ).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            if entry.get("detail_json"):
                try:
                    entry["detail"] = json.loads(entry.pop("detail_json"))
                except Exception:
                    entry["detail"] = None
            else:
                entry.pop("detail_json", None)
            out.append(entry)
        return out

    def note(self, job_id, *, actor, kind, detail=None):
        """Append one audit-trail row to ``job_history`` **without** touching status.

        Non-lifecycle actors (the commitment kernel, for instance) need to record
        that something happened to a Job.  ``from_status`` and ``to_status`` are the
        current status on both sides, so a note can never be mistaken for a
        lifecycle transition, and the row is visible in the Job timeline.
        """
        self._ensure_schema()
        conn = get_connection(self.db_path)
        row = conn.execute(
            "SELECT status, fencing_token FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"note: unknown job {job_id}")
        conn.execute(
            """INSERT INTO job_history
            (job_id, at, actor, kind, from_status, to_status, fencing_token, detail_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (str(job_id), time.time(), str(actor), str(kind), row["status"], row["status"],
             int(row["fencing_token"] or 0),
             json.dumps(dict(detail or {}), ensure_ascii=False)))
        conn.commit()
        return True

    def list_by_status(self, statuses, *, limit=100, job_id="", flow_id="",
                       root_event_id="", order_by="queue"):
        """List jobs by status, with optional **SQL-level** scoping.

        ``job_id`` / ``flow_id`` / ``root_event_id`` are applied inside the WHERE
        clause, so a bounded run never reads the whole table (or scans the job JSON
        directory) and then filters in Python.  The defaults reproduce the previous
        query exactly.
        """
        self._ensure_schema()
        statuses = list(statuses)
        if not statuses:
            return []
        placeholders = ", ".join("?" for _ in statuses)
        clauses = [f"status IN ({placeholders})"]
        params: list[Any] = list(statuses)
        for column, value in (("job_id", job_id), ("flow_id", flow_id),
                              ("root_event_id", root_event_id)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(str(value))
        order = ("updated_at DESC, created_at DESC" if order_by == "updated_desc"
                 else "priority ASC, created_at ASC")
        rows = get_connection(self.db_path).execute(
            "SELECT job_id, project_id, status, priority, assigned_instance, "
            "flow_id, root_event_id, "
            "next_run_at, created_at, updated_at, fencing_token, cancel_requested "
            "FROM jobs WHERE " + " AND ".join(clauses) +
            " ORDER BY " + order + " LIMIT ?",
            (*params, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]


    def outbox_enqueue(self, job_id, path, body):
        self._ensure_schema()
        now = _now()
        get_connection(self.db_path).execute(
            "INSERT INTO outbox(job_id, path, body, enqueued_at) VALUES (?, ?, ?, ?)",
            (job_id, path, body, now),
        )

    def outbox_pending(self, limit=50):
        self._ensure_schema()
        rows = get_connection(self.db_path).execute(
            """SELECT seq, job_id, path, body, enqueued_at, attempts, last_error
            FROM outbox WHERE delivered = 0 ORDER BY seq LIMIT ?""",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    def outbox_mark(self, seq, *, delivered, error=""):
        conn = get_connection(self.db_path)
        if delivered:
            conn.execute(
                "UPDATE outbox SET delivered = 1, last_error = ? WHERE seq = ?",
                (error, int(seq)),
            )
        else:
            conn.execute(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE seq = ?",
                (error, int(seq)),
            )

    def outbox_emit_legacy_json(self, seq):
        # Local projection lock does not block the queue DB during slow 9p I/O.
        import os, fcntl
        conn=get_connection(self.db_path)
        with self.db_path.with_suffix('.projection.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            row=conn.execute('SELECT job_id,path FROM outbox WHERE seq=?',(int(seq),)).fetchone()
            if not row:return
            try:
                record=self.get_record(row['job_id'])
                path=Path(row['path']);path.parent.mkdir(parents=True,exist_ok=True)
                tmp=path.with_name(path.name+f'.{os.getpid()}.outbox.tmp')
                tmp.write_text(json.dumps(record,ensure_ascii=False),encoding='utf-8');tmp.replace(path)
                self.outbox_mark(seq,delivered=True)
            except OSError as exc:
                self.outbox_mark(seq,delivered=False,error=str(exc))

    def lookup_by_request_id(self, request_id):
        """Look up a job by idempotency key (request_id).

        Returns the row dict or None.  Used by ApplicationService and the
        web API to enforce idempotent submissions.
        """
        if not request_id:
            return None
        self._ensure_schema()
        conn = get_connection(self.db_path)
        row = conn.execute(
            "SELECT * FROM jobs WHERE request_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (str(request_id),),
        ).fetchone()
        return dict(row) if row else None

    def submit_idempotent(self, *, request_id, request_fingerprint="",
                          project_id, request, title="", channel="",
                          sender_id="", sender_name="", persona_hint="",
                          origin_instance="", assigned_instance="",
                          intake_instance_id="", priority=100, flow_type="",
                          flow_version="", metadata=None):
        """Submit a job with ``request_id`` idempotency.

        * If no job exists for this ``request_id``, insert one (transactional).
        * If a job exists with the **same** ``request_fingerprint``, return
          the existing row (idempotent success).
        * If a job exists with a **different** ``request_fingerprint``, raise
          ``RuntimeError("idempotency_conflict")`` — caller must reject
          the duplicate with HTTP 409 / appropriate CLI exit.
        """
        self._ensure_schema()
        if not request_id:
            # No idempotency key — fall back to plain submit, but return the
            # same dict shape as the idempotent path (a record, not job_id).
            job_id = self.submit(
                project_id=project_id, request=request, title=title,
                channel=channel, sender_id=sender_id, sender_name=sender_name,
                persona_hint=persona_hint, origin_instance=origin_instance,
                assigned_instance=assigned_instance,
                intake_instance_id=intake_instance_id, priority=priority,
                flow_type=flow_type, flow_version=flow_version,
                metadata=metadata,
            )
            return self.get_record(job_id)
        conn = get_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT job_id, request_fingerprint, status FROM jobs "
                "WHERE request_id = ? LIMIT 1",
                (str(request_id),),
            ).fetchone()
            if row:
                existing_fp = row["request_fingerprint"] or ""
                if existing_fp and existing_fp != request_fingerprint:
                    conn.execute("ROLLBACK")
                    raise RuntimeError("idempotency_conflict")
                conn.execute("COMMIT")
                # Idempotent hit — return existing row
                return self.get_record(row["job_id"])
            # New row.  Generate job_id here so the unique index can catch
            # races on request_id.
            import uuid as _uuid
            job_id = "job_" + _uuid.uuid4().hex[:16]
            now = _now()
            conn.execute(
                """INSERT INTO jobs
                (job_id, project_id, title, request, channel, sender_id,
                 sender_name, persona_hint, origin_instance, assigned_instance,
                 intake_instance_id, priority, status, flow_type, flow_version,
                 revision, fencing_token, cancel_requested, next_run_at,
                 created_at, updated_at, metadata_json, request_id,
                 request_fingerprint)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,
                        'queued', ?, ?, 0, 0, 0, ?, ?, ?, ?, ?, ?)""",
                (job_id, project_id, title, request, channel, sender_id,
                 sender_name, persona_hint, origin_instance, assigned_instance,
                 intake_instance_id, priority, flow_type, flow_version,
                 now, now, now,
                 json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True),
                 str(request_id), str(request_fingerprint)),
            )
            conn.execute(
                "INSERT INTO ready_jobs(job_id, next_run_at, priority) VALUES (?, ?, ?)",
                (job_id, now, priority),
            )
            conn.execute("COMMIT")
            return self.get_record(job_id)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise

    def stats(self):
        self._ensure_schema()
        rows = get_connection(self.db_path).execute(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        ).fetchall()
        return {r["status"]: int(r["n"]) for r in rows}


def _row_to_record(row):
    out = dict(row)
    for json_col in ("intent_contract_json", "ready_event_ids_json",
                     "completed_event_ids_json", "suspended_flows_json",
                     "attachments_json", "metadata_json"):
        v = out.pop(json_col, None)
        if v:
            try:
                out[json_col.removesuffix("_json")] = json.loads(v)
            except Exception:
                out[json_col.removesuffix("_json")] = None
        else:
            out[json_col.removesuffix("_json")] = None
    from datetime import datetime, timezone
    for col in ("created_at", "updated_at", "started_at", "finished_at"):
        v = out.get(col)
        if isinstance(v, (int, float)) and v > 0:
            out[col] = datetime.fromtimestamp(float(v), tz=timezone.utc).isoformat()
    out.pop("schema_version", None)
    return out
