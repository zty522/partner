"""SQLite persistence for Partner-native subagents.

Location: ``<workspace>/state/subagents/subagents.db`` (WAL, foreign keys on,
busy timeout 30s).  Connections come from the existing
:mod:`partner.index.sqlite_base` helper, so the same filesystem policy (native
ext4 required, 9p/drvfs refused) applies to subagent state as to the indexed
resource layer.

Durability properties:

* every state change and its audit row are written in **one** SQLite
  transaction (``BEGIN IMMEDIATE``), so an audit entry can never claim a
  transition that did not commit;
* state transitions are compare-and-set (``UPDATE ... WHERE status IN (...)``),
  so concurrent ``cancel`` / ``interrupt`` / runner completion cannot overwrite
  each other.  The loser sees ``rowcount == 0`` and treats the state as stale;
* ``schema_meta.schema_version`` drives forward migrations (current: v1);
* restart recovery is :meth:`SubagentStore.recover_orphans`: rows in an active
  state whose ``owner_id`` is not a live manager instance are moved to
  ``interrupted`` (retryable) with an audit row.

The store is intentionally dumb: no threads, no policy.  Orchestration lives in
:mod:`partner.subagents.manager`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from partner.index.sqlite_base import get_connection

from .models import (
    ACTIVE_STATES,
    ERR_APPROVAL_NOT_FOUND,
    ERR_APPROVAL_STATE,
    ERR_MAX_ACTIVE,
    ERR_NAME_EXISTS,
    ERR_NOT_FOUND,
    ApprovalNotFound,
    ApprovalStateError,
    SubagentError,
    SubagentLimitError,
    SubagentNameError,
    SubagentNotFound,
    clip_text,
    now_ts,
    redact,
)

SCHEMA_VERSION = 1

_DDL_V1 = (
    """
    CREATE TABLE IF NOT EXISTS subagents (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        parent_name TEXT NOT NULL,
        root_name TEXT NOT NULL,
        depth INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL DEFAULT '',
        prompt TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        parent_session_id TEXT NOT NULL DEFAULT '',
        parent_agent TEXT NOT NULL DEFAULT '',
        child_session_id TEXT NOT NULL DEFAULT '',
        attempt INTEGER NOT NULL DEFAULT 1,
        requires_human INTEGER NOT NULL DEFAULT 0,
        approval_id TEXT NOT NULL DEFAULT '',
        approval_decision TEXT NOT NULL DEFAULT '',
        decided_by TEXT NOT NULL DEFAULT '',
        decision_role TEXT NOT NULL DEFAULT '',
        decision_reason TEXT NOT NULL DEFAULT '',
        feedback TEXT NOT NULL DEFAULT '',
        result_text TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        usage_json TEXT NOT NULL DEFAULT '{}',
        cost REAL NOT NULL DEFAULT 0.0,
        steps INTEGER NOT NULL DEFAULT 0,
        tool_calls INTEGER NOT NULL DEFAULT 0,
        elapsed_seconds REAL NOT NULL DEFAULT 0.0,
        owner_id TEXT NOT NULL DEFAULT '',
        owner_pid INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        started_at REAL,
        waiting_since REAL,
        ended_at REAL,
        updated_at REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_subagents_status ON subagents(status)",
    "CREATE INDEX IF NOT EXISTS idx_subagents_parent_session ON subagents(parent_session_id)",
    "CREATE INDEX IF NOT EXISTS idx_subagents_parent_name ON subagents(parent_name)",
    "CREATE INDEX IF NOT EXISTS idx_subagents_approval ON subagents(approval_id)",
    """
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subagent_id TEXT NOT NULL,
        agent_name TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL DEFAULT 'parent_to_child',
        kind TEXT NOT NULL DEFAULT 'steer',
        text TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        delivered_at REAL,
        meta_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_subagent ON messages(subagent_id, id)",
    """
    CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY,
        subagent_id TEXT NOT NULL,
        agent_name TEXT NOT NULL DEFAULT '',
        parent_session_id TEXT NOT NULL DEFAULT '',
        parent_agent TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'completion',
        status TEXT NOT NULL DEFAULT 'pending',
        requires_human INTEGER NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '',
        result_text TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        decided_at REAL,
        decided_by TEXT NOT NULL DEFAULT '',
        decision_role TEXT NOT NULL DEFAULT '',
        decision_reason TEXT NOT NULL DEFAULT '',
        feedback TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status)",
    "CREATE INDEX IF NOT EXISTS idx_approvals_subagent ON approvals(subagent_id)",
    """
    CREATE TABLE IF NOT EXISTS parent_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_session_id TEXT NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        meta_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_parent_messages_session ON parent_messages(parent_session_id, id)",
    """
    CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        action TEXT NOT NULL,
        subagent_id TEXT NOT NULL DEFAULT '',
        agent_name TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT 'system',
        detail_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_subagent ON audit(subagent_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_action ON audit(action, id)",
)

#: Forward migrations keyed by target version.  v1 is the bootstrap schema.
MIGRATIONS = {1: _DDL_V1}

_JSON_FIELDS = {
    "result_json": "result",
    "usage_json": "usage",
    "metadata_json": "metadata",
    "detail_json": "detail",
    "meta_json": "meta",
}


def _json_dumps(value: Any) -> str:
    try:
        return json.dumps(value if value is not None else {}, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps({"unserializable": repr(value)[:200]}, ensure_ascii=False)


def _json_loads(raw: Any, default: Any = None) -> Any:
    if raw in (None, ""):
        return {} if default is None else default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {} if default is None else default
    return value


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    for column, key in _JSON_FIELDS.items():
        if column in data:
            data[key] = _json_loads(data.get(column))
            data.pop(column, None)
    return data


class SubagentStore:
    """Durable store for one workspace's subagent state."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.state_dir = self.workspace / "state" / "subagents"
        self.db_path = self.state_dir / "subagents.db"
        self._lock = threading.RLock()
        self._local = threading.local()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._conn()  # fail fast on filesystem policy / permission problems
        self.ensure_schema()

    # -- connection / transactions -----------------------------------------

    def _conn(self) -> sqlite3.Connection:
        return get_connection(self.db_path)

    @property
    def _tx_depth(self) -> int:
        return int(getattr(self._local, "tx_depth", 0))

    @contextmanager
    def transaction(self):
        """Reentrant write transaction on the current thread's connection.

        The outer-most block acquires the store lock and issues
        ``BEGIN IMMEDIATE``; nested store calls join it.  Any exception rolls
        the whole block back, so state + audit stay consistent.
        """
        with self._lock:
            depth = self._tx_depth
            conn = self._conn()
            if depth == 0:
                conn.execute("BEGIN IMMEDIATE")
            self._local.tx_depth = depth + 1
            try:
                yield conn
            except BaseException:
                self._local.tx_depth = depth
                if depth == 0:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            else:
                self._local.tx_depth = depth
                if depth == 0:
                    try:
                        conn.execute("COMMIT")
                    except sqlite3.Error:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise

    def ensure_schema(self) -> int:
        """Create/upgrade the schema; return the current schema version."""
        with self.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_meta ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            current = 0
            if row is not None:
                try:
                    current = int(row["value"])
                except (TypeError, ValueError):
                    current = 0
            if current > SCHEMA_VERSION:
                raise SubagentError(
                    f"subagent state schema v{current} is newer than supported v{SCHEMA_VERSION}",
                    code="ERR_SUBAGENT_SCHEMA",
                )
            target = current
            for version in range(current + 1, SCHEMA_VERSION + 1):
                statements = MIGRATIONS.get(version)
                if not statements:
                    continue
                for statement in statements:
                    conn.execute(statement)
                target = version
            if target != current or row is None:
                conn.execute(
                    "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(target),),
                )
            # ``migrated_at`` is informational only.
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('migrated_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(now_ts()),),
            )
            return target

    def schema_version(self) -> int:
        row = self._conn().execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        return int(row["value"]) if row is not None else 0

    # -- audit --------------------------------------------------------------

    def add_audit(
        self,
        action: str,
        *,
        actor: str = "system",
        subagent_id: str = "",
        agent_name: str = "",
        detail: Optional[Mapping[str, Any]] = None,
        ts: Optional[float] = None,
    ) -> int:
        safe_detail = redact(dict(detail or {}))
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO audit(ts, action, subagent_id, agent_name, actor, detail_json) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (
                    float(ts if ts is not None else now_ts()),
                    clip_text(action, 120),
                    str(subagent_id or ""),
                    str(agent_name or ""),
                    str(actor or "system")[:64],
                    _json_dumps(safe_detail),
                ),
            )
            return int(cursor.lastrowid)

    def list_audit(
        self,
        *,
        agent_id: str = "",
        agent_name: str = "",
        action: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        limit = max(1, min(2000, int(limit or 100)))
        clauses: List[str] = []
        params: List[Any] = []
        if agent_id:
            clauses.append("subagent_id = ?")
            params.append(agent_id)
        if agent_name:
            clauses.append("agent_name = ?")
            params.append(agent_name)
        if action:
            clauses.append("action = ?")
            params.append(action)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn().execute(
            f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?", (*params, limit)
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in reversed(rows):
            item = dict(row)
            item["detail"] = _json_loads(item.pop("detail_json", "{}"))
            out.append(item)
        return out

    # -- subagents ----------------------------------------------------------

    def create_subagent(
        self,
        record: Mapping[str, Any],
        *,
        audit: Optional[Mapping[str, Any]] = None,
        max_active: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Insert a queued child; optionally enforce shared capacity atomically.

        The active-count check and the insert happen inside the same
        ``BEGIN IMMEDIATE`` transaction, so two concurrent spawns cannot both
        slip under ``max_active``.
        """
        data = dict(record)
        data.setdefault("created_at", now_ts())
        data.setdefault("updated_at", data["created_at"])
        columns = list(data.keys())
        values = [_json_dumps(v) if col in _JSON_FIELDS else v for col, v in data.items()]
        placeholders = ", ".join("?" for _ in columns)
        with self.transaction() as conn:
            if max_active is not None:
                active = self.count_active()
                if active >= int(max_active):
                    raise SubagentLimitError(
                        f"maxActive={int(max_active)} reached; wait for a child to settle "
                        "or cancel/interrupt one",
                        code=ERR_MAX_ACTIVE,
                    )
            try:
                conn.execute(
                    f"INSERT INTO subagents({', '.join(columns)}) VALUES({placeholders})",
                    values,
                )
            except sqlite3.IntegrityError as exc:
                raise SubagentNameError(
                    f"subagent name already exists: {data.get('name')}",
                    code=ERR_NAME_EXISTS,
                ) from exc
            if audit:
                self.add_audit(**audit)
        row = self.get_subagent(str(data["id"]))
        assert row is not None
        return row

    def get_subagent(self, ref: str) -> Optional[Dict[str, Any]]:
        ref = str(ref or "").strip()
        if not ref:
            return None
        conn = self._conn()
        row = conn.execute("SELECT * FROM subagents WHERE id = ?", (ref,)).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM subagents WHERE name = ?", (ref,)).fetchone()
        return _row_to_dict(row)

    def require_subagent(self, ref: str) -> Dict[str, Any]:
        row = self.get_subagent(ref)
        if row is None:
            raise SubagentNotFound(f"subagent not found: {ref}")
        return row

    def list_subagents(
        self,
        *,
        parent_session_id: str = "",
        parent: str = "",
        status: str = "",
        statuses: Optional[Iterable[str]] = None,
        root: str = "",
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if parent_session_id:
            clauses.append("parent_session_id = ?")
            params.append(parent_session_id)
        if parent:
            clauses.append("parent_name = ?")
            params.append(parent)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if statuses:
            items = [str(item) for item in statuses]
            if items:
                clauses.append("status IN (" + ", ".join("?" for _ in items) + ")")
                params.extend(items)
        if root:
            clauses.append("root_name = ?")
            params.append(root)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn().execute(
            f"SELECT * FROM subagents{where} ORDER BY created_at ASC, id ASC LIMIT ?",
            (*params, max(1, min(2000, int(limit or 500)))),
        ).fetchall()
        return [item for item in (_row_to_dict(row) for row in rows) if item is not None]

    def transition(
        self,
        agent_id: str,
        from_states: Iterable[str],
        to_state: str,
        *,
        fields: Optional[Mapping[str, Any]] = None,
        audit: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        """Compare-and-set status transition + optional audit, atomically.

        Returns ``True`` only when the row was in one of ``from_states``; a
        ``False`` means a concurrent writer won (the caller treats the outcome
        as stale and must not write fields).
        """
        allowed = [str(item) for item in from_states]
        if not allowed:
            return False
        data = dict(fields or {})
        data["status"] = to_state
        data["updated_at"] = now_ts()
        sets = ", ".join(f"{column} = ?" for column in data)
        values = [_json_dumps(v) if col in _JSON_FIELDS else v for col, v in data.items()]
        placeholders = ", ".join("?" for _ in allowed)
        with self.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE subagents SET {sets} WHERE id = ? AND status IN ({placeholders})",
                (*values, agent_id, *allowed),
            )
            changed = cursor.rowcount > 0
            if changed and audit:
                self.add_audit(**audit)
            return changed

    def update(
        self,
        agent_id: str,
        fields: Mapping[str, Any],
        *,
        audit: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        data = dict(fields)
        data["updated_at"] = now_ts()
        sets = ", ".join(f"{column} = ?" for column in data)
        values = [_json_dumps(v) if col in _JSON_FIELDS else v for col, v in data.items()]
        with self.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE subagents SET {sets} WHERE id = ?", (*values, agent_id)
            )
            changed = cursor.rowcount > 0
            if changed and audit:
                self.add_audit(**audit)
            return changed

    def count_active(self) -> int:
        placeholders = ", ".join("?" for _ in ACTIVE_STATES)
        row = self._conn().execute(
            f"SELECT COUNT(*) AS n FROM subagents WHERE status IN ({placeholders})",
            tuple(ACTIVE_STATES),
        ).fetchone()
        return int(row["n"] if row is not None else 0)

    def count_by_status(self) -> Dict[str, int]:
        rows = self._conn().execute(
            "SELECT status, COUNT(*) AS n FROM subagents GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def active_children(self) -> List[Dict[str, Any]]:
        return self.list_subagents(statuses=ACTIVE_STATES)

    # -- messages -----------------------------------------------------------

    def add_message(
        self,
        *,
        subagent_id: str,
        agent_name: str = "",
        direction: str = "parent_to_child",
        kind: str = "steer",
        text: str = "",
        delivered_at: Optional[float] = None,
        meta: Optional[Mapping[str, Any]] = None,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        created = float(ts if ts is not None else now_ts())
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO messages(subagent_id, agent_name, direction, kind, text, "
                "created_at, delivered_at, meta_json) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    subagent_id,
                    agent_name,
                    direction,
                    kind,
                    clip_text(text, 8000),
                    created,
                    delivered_at,
                    _json_dumps(redact(dict(meta or {}))),
                ),
            )
            message_id = int(cursor.lastrowid)
        return {
            "id": message_id,
            "subagent_id": subagent_id,
            "agent_name": agent_name,
            "direction": direction,
            "kind": kind,
            "text": clip_text(text, 8000),
            "created_at": created,
            "delivered_at": delivered_at,
        }

    def mark_messages_delivered(self, message_ids: Sequence[int], *, ts: Optional[float] = None) -> List[int]:
        ids = [int(item) for item in message_ids or [] if item is not None]
        if not ids:
            return []
        moment = float(ts if ts is not None else now_ts())
        with self.transaction() as conn:
            placeholders = ", ".join("?" for _ in ids)
            conn.execute(
                f"UPDATE messages SET delivered_at = ? WHERE id IN ({placeholders}) AND delivered_at IS NULL",
                (moment, *ids),
            )
        return ids

    def list_messages(self, subagent_id: str, *, limit: int = 200) -> List[Dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM messages WHERE subagent_id = ? ORDER BY id ASC LIMIT ?",
            (subagent_id, max(1, min(1000, int(limit or 200)))),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["meta"] = _json_loads(item.pop("meta_json", "{}"))
            out.append(item)
        return out

    def pending_messages(self, subagent_id: str, *, kinds: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        rows = self.list_messages(subagent_id, limit=500)
        kinds_set = set(kinds or [])
        return [
            row for row in rows
            if row.get("delivered_at") is None and (not kinds_set or row.get("kind") in kinds_set)
        ]

    # -- approvals ----------------------------------------------------------

    def create_approval(self, record: Mapping[str, Any], *, audit: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        data = dict(record)
        data.setdefault("created_at", now_ts())
        columns = list(data.keys())
        values = [_json_dumps(v) if col in _JSON_FIELDS else v for col, v in data.items()]
        placeholders = ", ".join("?" for _ in columns)
        with self.transaction() as conn:
            conn.execute(
                f"INSERT INTO approvals({', '.join(columns)}) VALUES({placeholders})",
                values,
            )
            if audit:
                self.add_audit(**audit)
        row = self.get_approval(str(data["id"]))
        assert row is not None
        return row

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn().execute(
            "SELECT * FROM approvals WHERE id = ?", (str(approval_id or ""),)
        ).fetchone()
        return _row_to_dict(row)

    def require_approval(self, approval_id: str) -> Dict[str, Any]:
        row = self.get_approval(approval_id)
        if row is None:
            raise ApprovalNotFound(f"approval not found: {approval_id}")
        return row

    def list_approvals(
        self,
        *,
        status: str = "",
        subagent_id: str = "",
        requires_human: Optional[bool] = None,
        parent_session_id: str = "",
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if subagent_id:
            clauses.append("subagent_id = ?")
            params.append(subagent_id)
        if requires_human is not None:
            clauses.append("requires_human = ?")
            params.append(1 if requires_human else 0)
        if parent_session_id:
            clauses.append("parent_session_id = ?")
            params.append(parent_session_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn().execute(
            f"SELECT * FROM approvals{where} ORDER BY created_at ASC, id ASC LIMIT ?",
            (*params, max(1, min(2000, int(limit or 500)))),
        ).fetchall()
        return [item for item in (_row_to_dict(row) for row in rows) if item is not None]

    def decide_approval(
        self,
        approval_id: str,
        from_statuses: Iterable[str],
        fields: Mapping[str, Any],
        *,
        audit: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        allowed = [str(item) for item in from_statuses]
        if not allowed:
            return False
        data = dict(fields)
        sets = ", ".join(f"{column} = ?" for column in data)
        values = [_json_dumps(v) if col in _JSON_FIELDS else v for col, v in data.items()]
        placeholders = ", ".join("?" for _ in allowed)
        with self.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE approvals SET {sets} WHERE id = ? AND status IN ({placeholders})",
                (*values, approval_id, *allowed),
            )
            changed = cursor.rowcount > 0
            if changed and audit:
                self.add_audit(**audit)
            return changed

    def withdraw_pending_approvals(
        self,
        subagent_id: str,
        *,
        reason: str = "",
        actor: str = "system",
        agent_name: str = "",
    ) -> List[str]:
        """Withdraw pending approvals for a child that was interrupted/cancelled."""
        pending = self.list_approvals(status="pending", subagent_id=subagent_id)
        withdrawn: List[str] = []
        with self.transaction() as conn:
            for row in pending:
                approval_id = str(row["id"])
                changed = self.decide_approval(
                    approval_id,
                    ("pending",),
                    {
                        "status": "withdrawn",
                        "decided_at": now_ts(),
                        "decided_by": actor,
                        "decision_role": actor,
                        "decision_reason": reason,
                    },
                    audit={
                        "action": "approval.withdrawn",
                        "actor": actor,
                        "subagent_id": subagent_id,
                        "agent_name": agent_name or str(row.get("agent_name") or ""),
                        "detail": {"approval_id": approval_id, "reason": reason},
                    },
                )
                if changed:
                    withdrawn.append(approval_id)
        return withdrawn

    # -- parent inbox -------------------------------------------------------

    def add_parent_message(
        self,
        parent_session_id: str,
        text: str,
        *,
        meta: Optional[Mapping[str, Any]] = None,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        created = float(ts if ts is not None else now_ts())
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO parent_messages(parent_session_id, text, created_at, meta_json) "
                "VALUES(?, ?, ?, ?)",
                (str(parent_session_id or ""), clip_text(text, 8000), created, _json_dumps(redact(dict(meta or {})))),
            )
            row_id = int(cursor.lastrowid)
        return {
            "id": row_id,
            "parent_session_id": str(parent_session_id or ""),
            "text": clip_text(text, 8000),
            "created_at": created,
        }

    def list_parent_messages(self, parent_session_id: str = "", *, limit: int = 100) -> List[Dict[str, Any]]:
        if parent_session_id:
            rows = self._conn().execute(
                "SELECT * FROM parent_messages WHERE parent_session_id = ? ORDER BY id ASC LIMIT ?",
                (parent_session_id, max(1, min(1000, int(limit or 100)))),
            ).fetchall()
        else:
            rows = self._conn().execute(
                "SELECT * FROM parent_messages ORDER BY id ASC LIMIT ?",
                (max(1, min(1000, int(limit or 100))),),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["meta"] = _json_loads(item.pop("meta_json", "{}"))
            out.append(item)
        return out

    # -- restart recovery ---------------------------------------------------

    def recover_orphans(
        self,
        live_owner_ids: Iterable[str],
        *,
        actor: str = "system",
        reason: str = "orphaned: manager restarted while child was active",
    ) -> List[Dict[str, Any]]:
        """Move active rows not owned by a live manager to ``interrupted``.

        ``queued`` / ``running`` / ``waiting`` rows from a dead process (or a
        manager that unregistered itself) cannot make progress; ``interrupted``
        keeps them retryable.  Rows waiting for parent approval are **not**
        orphans: their approval record was already durable, so a restart keeps
        the queue intact.
        """
        live = {str(item) for item in live_owner_ids}
        active = self.list_subagents(statuses=ACTIVE_STATES)
        reclaimed: List[Dict[str, Any]] = []
        moment = now_ts()
        for row in active:
            owner = str(row.get("owner_id") or "")
            if owner and owner in live:
                continue
            reclaimed.append(row)
        result: List[Dict[str, Any]] = []
        for row in reclaimed:
            agent_id = str(row["id"])
            name = str(row["name"])
            changed = self.transition(
                agent_id,
                ACTIVE_STATES,
                "interrupted",
                fields={
                    "error": reason,
                    "ended_at": moment,
                    "waiting_since": None,
                },
                audit={
                    "action": "recover.orphan",
                    "actor": actor,
                    "subagent_id": agent_id,
                    "agent_name": name,
                    "detail": {
                        "previous_status": row.get("status"),
                        "previous_owner": row.get("owner_id"),
                        "reason": reason,
                    },
                },
            )
            if changed:
                updated = self.get_subagent(agent_id)
                if updated is not None:
                    result.append(updated)
        return result

    def close(self) -> None:
        # Connections are thread-local and cached process-wide by sqlite_base;
        # we deliberately do not close them here (other repositories sharing
        # the same thread may still use them).  Kept for API symmetry.
        return None


__all__ = ["MIGRATIONS", "SCHEMA_VERSION", "SubagentStore"]
