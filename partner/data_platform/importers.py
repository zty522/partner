"""Adapters that project existing workspace stores into the data base.

Each importer reads one existing authoritative format and never mutates it:

======================  ============================================  ==============
Source                  Location                                      Entity types
======================  ============================================  ==============
session log             ``sessions/<id>/session.v1.jsonl``            session,
                        (plus ``header.json``)                        message,
                                                                      tool_call,
                                                                      subagent
job queue               ``state/runtime/*/jobs.db``                   job
approvals               ``state/web/approvals.json``                  approval
subagent records        ``state/subagents/**/*.json(l)``              subagent
evidence gate ledger    ``state/evidence_gate/ledger.jsonl``          claim, verdict
evolution decisions     ``state/evolution/decisions/*.json``          claim, verdict
evolution ledger        ``state/evolution/ledger.jsonl``              claim, verdict
commitments             ``state/commitments/*/*/bet.json`` +          claim, verdict
                        ``settlement/*.json``
source claims           ``sources.db`` (``source_claims``)            claim
eval runs               ``state/eval_platform/runs/*/result.json``    eval_result
artifacts               ``state/runtime/*/artifacts.db``              artifact
======================  ============================================  ==============

Missing/malformed source files are reported in ``ImportReport.skipped`` /
``warnings``; they never crash the import and never stop other groups.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    ImportReport,
    RecordDraft,
    canonical_json,
    iso_from_epoch,
    now_ts,
    sha256_json,
    sha256_text,
    to_epoch,
)
from .store import DataStore

#: Import groups (used by API/CLI ``--only`` and tests).
IMPORT_GROUPS = (
    "sessions",
    "jobs",
    "approvals",
    "subagents",
    "claims",
    "evaluations",
    "artifacts",
)

MAX_SESSIONS = 5000
MAX_JSONL_LINES = 200_000
MAX_JOBS = 20_000
MAX_LEDGER_LINES = 20_000
MAX_SUBAGENT_FILES = 5000
MAX_ARTIFACTS = 20_000


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _iter_jsonl(path: Path, *, max_lines: int = MAX_JSONL_LINES) -> Iterable[tuple[int, int, dict[str, Any]]]:
    """Yield ``(line_no, byte_offset, obj)``; malformed lines are skipped."""
    offset = 0
    try:
        handle = path.open("rb")
    except OSError:
        return
    with handle:
        for line_no, raw in enumerate(handle, start=1):
            if line_no > max_lines:
                break
            line_offset = offset
            offset += len(raw)
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield line_no, line_offset, obj


def _rel(path: Path, workspace: Path) -> str:
    try:
        return str(path.resolve().relative_to(workspace))
    except ValueError:
        return str(path)


class WorkspaceImporter:
    """Project one workspace into a :class:`DataStore`."""

    def __init__(
        self,
        store: DataStore,
        *,
        redact: bool = True,
        groups: Sequence[str] | None = None,
        workspace: Path | None = None,
    ) -> None:
        self.store = store
        self.workspace = Path(workspace or store.workspace).expanduser().resolve()
        self.redact = redact
        self.groups = tuple(groups) if groups else IMPORT_GROUPS
        for group in self.groups:
            if group not in IMPORT_GROUPS:
                raise ValueError(f"unknown import group {group!r}")
        self.report = ImportReport(imported_at=now_ts(), source="workspace")
        self._edges: list[tuple[str, str, str]] = []
        self._session_meta: dict[str, dict[str, Any]] = {}
        self._turn_index: dict[str, str] = {}
        self._call_index: dict[str, str] = {}
        self._claim_ids: set[str] = set()

    # -- reporting helpers ------------------------------------------------
    def _skip(self, group: str, path: Any, reason: str, **extra: Any) -> None:
        item = {"group": group, "path": str(path), "reason": reason}
        item.update(extra)
        if len(self.report.skipped) < 500:
            self.report.skipped.append(item)

    def _warn(self, message: str) -> None:
        if len(self.report.warnings) < 200:
            self.report.warnings.append(message)

    def _upsert(self, draft: RecordDraft) -> str | None:
        try:
            record_id, outcome, _version = self.store.upsert_record(draft, redact=self.redact)
        except Exception as exc:  # noqa: BLE001 - one bad record must not kill the import
            self._skip(draft.entity_type, draft.source_ref or draft.canonical_id, f"upsert failed: {exc}")
            return None
        if outcome == "created":
            self.report.records_created += 1
        elif outcome == "updated":
            self.report.records_updated += 1
        else:
            self.report.records_unchanged += 1
        if outcome != "unchanged":
            self.report.by_entity[draft.entity_type] = self.report.by_entity.get(draft.entity_type, 0) + 1
            if self.redact:
                self.report.redacted_fields += 1 if self._looks_sensitive(draft) else 0
        return record_id

    @staticmethod
    def _looks_sensitive(draft: RecordDraft) -> bool:
        from .redaction import scan_text, scan_value

        return bool(
            scan_value(draft.payload)
            or scan_text(draft.content_text)
            or scan_text(draft.title)
        )

    def _edge(self, source: str, target: str, relation: str) -> None:
        self._edges.append((source, target, relation))

    # -- entry point ------------------------------------------------------
    def run(self) -> ImportReport:
        dispatch = [
            ("sessions", self._import_sessions),
            ("subagents", self._import_subagent_records),
            ("jobs", self._import_jobs),
            ("approvals", self._import_approvals),
            ("claims", self._import_evidence_gate),
            ("claims", self._import_evolution_decisions),
            ("claims", self._import_evolution_ledger),
            ("claims", self._import_commitments),
            ("claims", self._import_source_claims),
            ("evaluations", self._import_eval_runs),
            ("artifacts", self._import_artifacts),
        ]
        for group, fn in dispatch:
            if group not in self.groups:
                continue
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - importer robustness
                self._skip(group, "", f"group failed: {type(exc).__name__}: {exc}")
        self._apply_edges()
        batch_id = f"imp_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        self.report.batch_id = batch_id
        self.store.record_import_batch(
            self.report, batch_id, "workspace",
            {"groups": list(self.groups), "redact": self.redact, "edges_pending": len(self._edges)},
        )
        return self.report

    def _apply_edges(self) -> None:
        for source, target, relation in self._edges:
            if source == target:
                continue
            added = self.store.add_edge(source, target, relation, require_endpoints=True)
            if added:
                self.report.edges_added += 1
            elif self.store.has_edge(source, target, relation):
                continue  # duplicate edge from a second importer, already recorded
            else:
                # Missing endpoints are expected when e.g. a message references a
                # session outside the import window; keep them visible.
                if len(self.report.skipped) < 500:
                    self.report.skipped.append({
                        "group": "lineage", "source": source, "target": target,
                        "relation": relation, "reason": "endpoint not imported",
                    })

    # -- sessions / messages / tool calls ---------------------------------
    def _import_sessions(self) -> None:
        sessions_dir = self.workspace / "sessions"
        if not sessions_dir.is_dir():
            return
        dirs = sorted(
            (p for p in sessions_dir.iterdir() if p.is_dir() and p.name.startswith("sess_")),
            key=lambda p: p.name,
        )
        if len(dirs) > MAX_SESSIONS:
            self._warn(f"sessions truncated at {MAX_SESSIONS} of {len(dirs)}")
            dirs = dirs[:MAX_SESSIONS]
        for session_dir in dirs:
            self._import_one_session(session_dir, sessions_dir)

    def _import_one_session(self, session_dir: Path, sessions_dir: Path) -> None:
        log_path = session_dir / "session.v1.jsonl"
        header_path = session_dir / "header.json"
        if not log_path.is_file():
            self._skip("sessions", session_dir, "missing session.v1.jsonl")
            return
        header: dict[str, Any] = {}
        try:
            if header_path.is_file():
                header = json.loads(header_path.read_text(encoding="utf-8"))
                if not isinstance(header, dict):
                    header = {}
        except (OSError, json.JSONDecodeError) as exc:
            self._warn(f"{header_path}: unreadable header ({exc})")
        log_sha = _file_sha256(log_path)
        rel_log = _rel(log_path, self.workspace)
        header_sha = _file_sha256(header_path) if header_path.is_file() else ""

        events: list[tuple[int, int, dict[str, Any]]] = list(_iter_jsonl(log_path))
        session_id = str(header.get("session_id") or session_dir.name)
        first_ts = None
        last_ts = None
        title = str(header.get("title") or "")
        model = str(header.get("model") or "")
        event_types: dict[str, int] = {}
        turn_count = 0
        user_texts: list[str] = []
        message_events: list[tuple[int, int, dict[str, Any]]] = []
        call_events: dict[str, dict[str, Any]] = {}
        result_events: dict[str, dict[str, Any]] = {}
        subagent_groups: dict[str, list[dict[str, Any]]] = {}
        error_text = ""

        for line_no, byte_offset, ev in events:
            etype = str(ev.get("type") or "")
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            ts = ev.get("ts")
            created = to_epoch(ts)
            if created is not None:
                first_ts = created if first_ts is None else min(first_ts, created)
                last_ts = created if last_ts is None else max(last_ts, created)
            event_types[etype] = event_types.get(etype, 0) + 1
            sid = str(ev.get("session_id") or session_id)
            turn_id = str(ev.get("turn_id") or "")
            if turn_id:
                self._turn_index.setdefault(turn_id, sid)
            if etype == "session/title":
                title = str(data.get("title") or title)
            elif etype == "turn/started":
                turn_count += 1
                if data.get("text"):
                    user_texts.append(str(data["text"]))
            elif etype in {"message/user", "message/assistant"}:
                message_events.append((line_no, byte_offset, ev))
            elif etype == "tool/call":
                cid = str(data.get("call_id") or f"{sid}:{ev.get('seq')}")
                call_events[cid] = {"line_no": line_no, "offset": byte_offset, "ev": ev, "data": data}
            elif etype == "tool/result":
                cid = str(data.get("call_id") or "")
                if cid:
                    result_events[cid] = {"line_no": line_no, "offset": byte_offset, "ev": ev, "data": data}
            elif etype == "error":
                error_text = str(data.get("message") or data.get("code") or error_text)[:500]
            elif etype.startswith("subagent") or data.get("subagent_id"):
                sub_id = str(data.get("subagent_id") or data.get("id") or "")
                if sub_id:
                    subagent_groups.setdefault(sub_id, []).append({
                        "line_no": line_no, "offset": byte_offset, "type": etype,
                        "ts": ts, "turn_id": turn_id, "data": data,
                    })

        content_head = " ".join(user_texts)[:2000]
        status = "error" if error_text else ("ended" if events and str(events[-1][2].get("type")) == "turn/ended" else "active")
        session_payload = {
            "session_id": session_id,
            "title": title,
            "model": model,
            "workspace": header.get("workspace") or "",
            "app_version": header.get("app_version") or "",
            "event_count": len(events),
            "event_types": dict(sorted(event_types.items())),
            "turn_count": turn_count,
            "tool_call_count": len(call_events),
            "last_seq": int(events[-1][2].get("seq") or 0) if events else 0,
            "status": status,
            "error": error_text,
            "source": {"path": rel_log, "sha256": log_sha, "header_sha256": header_sha,
                       "header": header},
        }
        session_draft = RecordDraft(
            entity_type="session",
            canonical_id=session_id,
            payload=session_payload,
            title=title or (user_texts[0][:80] if user_texts else session_id),
            content_text=content_head,
            status=status,
            source_system="sessions",
            source_ref=rel_log,
            source_version="session.v1",
            created_at=first_ts or to_epoch(header.get("created_at")),
            updated_at=last_ts or to_epoch(header.get("updated_at")),
            provenance=[
                {"ref_type": "file", "ref": rel_log, "sha256": log_sha, "version": "session.v1",
                 "detail": {"kind": "session_log", "path": str(log_path), "session_id": session_id}},
                *([{"ref_type": "file", "ref": _rel(header_path, self.workspace),
                    "sha256": header_sha, "version": "v1",
                    "detail": {"kind": "session_header", "path": str(header_path)}}]
                  if header_path.is_file() else []),
            ],
        )
        session_rid = self._upsert(session_draft)
        if session_rid is None:
            return
        self._session_meta[session_id] = {"record_id": session_rid, "title": title,
                                          "turn_ids": set(), "message_ids": set()}

        for line_no, byte_offset, ev in message_events:
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            etype = str(ev.get("type"))
            role = "user" if etype == "message/user" else "assistant"
            message_id = str(data.get("message_id") or f"{session_id}:{ev.get('seq')}")
            text = str(data.get("text") or "")
            status = str(data.get("status") or ("done" if role == "user" else "thinking"))
            turn_id = str(ev.get("turn_id") or "")
            payload = {
                "message_id": message_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "role": role,
                "text": text,
                "status": status,
                "model": data.get("model") or "",
                "elapsed_seconds": data.get("elapsed_seconds"),
                "usage": data.get("usage"),
                "seq": ev.get("seq"),
                "ts": ev.get("ts"),
                "source": {"path": rel_log, "line": line_no, "byte_offset": byte_offset},
            }
            draft = RecordDraft(
                entity_type="message",
                canonical_id=message_id,
                payload=payload,
                title=f"{role}: {text[:80]}",
                content_text=text,
                status=status,
                source_system="sessions",
                source_ref=rel_log,
                source_version="session.v1",
                created_at=to_epoch(ev.get("ts")),
                updated_at=to_epoch(ev.get("ts")),
                provenance=[{
                    "ref_type": "file", "ref": f"{rel_log}#L{line_no}", "sha256": log_sha,
                    "version": "session.v1",
                    "detail": {"kind": "session_event", "path": str(log_path),
                               "line": line_no, "byte_offset": byte_offset,
                               "event_type": etype, "session_id": session_id},
                }],
            )
            rid = self._upsert(draft)
            if rid:
                self._session_meta[session_id]["turn_ids"].add(turn_id) if turn_id else None
                self._session_meta[session_id]["message_ids"].add(message_id)
                self._edge(rid, session_rid, "belongs_to")

        for call_id, info in call_events.items():
            data = info["data"]
            ev = info["ev"]
            result = result_events.get(call_id, {})
            rdata = result.get("data") if isinstance(result.get("data"), dict) else {}
            if rdata:
                ok = rdata.get("ok")
                status = "ok" if ok is True else ("error" if ok is False or rdata.get("error") else "done")
            else:
                status = "pending"
            arguments = data.get("arguments")
            result_content = rdata.get("content")
            payload = {
                "call_id": call_id,
                "session_id": session_id,
                "turn_id": str(ev.get("turn_id") or ""),
                "tool": str(data.get("tool") or ""),
                "arguments": arguments,
                "result": result_content,
                "ok": rdata.get("ok"),
                "error": rdata.get("error") or "",
                "duration_ms": rdata.get("duration_ms"),
                "status": status,
                "request_seq": ev.get("seq"),
                "result_seq": result.get("ev", {}).get("seq") if result else None,
                "ts": ev.get("ts"),
                "source": {"path": rel_log, "line": info["line_no"],
                           "byte_offset": info["offset"]},
            }
            content_text = " ".join([
                str(data.get("tool") or ""),
                str(json.dumps(arguments, ensure_ascii=False, default=str))[:800] if arguments is not None else "",
                str(result_content or "")[:1200],
            ]).strip()
            draft = RecordDraft(
                entity_type="tool_call",
                canonical_id=call_id,
                payload=payload,
                title=f"{data.get('tool') or 'tool'} · {call_id}",
                content_text=content_text,
                status=status,
                source_system="sessions",
                source_ref=rel_log,
                source_version="session.v1",
                created_at=to_epoch(ev.get("ts")),
                updated_at=to_epoch((result.get("ev") or {}).get("ts")) or to_epoch(ev.get("ts")),
                provenance=[{
                    "ref_type": "file", "ref": f"{rel_log}#L{info['line_no']}", "sha256": log_sha,
                    "version": "session.v1",
                    "detail": {"kind": "session_event", "path": str(log_path),
                               "line": info["line_no"], "byte_offset": info["offset"],
                               "event_type": "tool/call", "session_id": session_id},
                }],
            )
            rid = self._upsert(draft)
            if rid:
                self._call_index[call_id] = rid
                self._edge(rid, session_rid, "belongs_to")

        for sub_id, group in subagent_groups.items():
            self._emit_subagent_from_events(session_id, session_rid, sub_id, group, rel_log,
                                            log_path, log_sha)

    def _emit_subagent_from_events(
        self,
        session_id: str,
        session_rid: str,
        subagent_id: str,
        group: list[dict[str, Any]],
        rel_log: str,
        log_path: Path,
        log_sha: str,
    ) -> None:
        last = group[-1]
        last_type = str(last.get("type") or "")
        suffix = last_type.split("/")[-1]
        status_map = {
            "spawned": "spawned", "started": "running", "running": "running",
            "waiting_parent_approval": "waiting_parent_approval",
            "waiting_approval": "waiting_parent_approval",
            "completed": "completed", "accepted": "accepted", "approved": "accepted",
            "rejected": "rejected", "cancelled": "cancelled", "canceled": "cancelled",
            "failed": "failed", "error": "failed", "interrupted": "interrupted",
            "resumed": "running", "steered": "running",
        }
        status = status_map.get(suffix, "running")
        first = group[0]
        data0 = first.get("data") or {}
        data_last = last.get("data") or {}
        parent_turn = str(first.get("turn_id") or "")
        payload = {
            "subagent_id": subagent_id,
            "parent_session_id": session_id,
            "parent_turn_id": parent_turn,
            "name": data0.get("name") or data_last.get("name") or subagent_id,
            "status": status,
            "created_at": first.get("ts"),
            "updated_at": last.get("ts"),
            "was_spawned_in_session_log": True,
            "events": [
                {"type": item["type"], "ts": item["ts"], "line": item["line_no"],
                 "data_excerpt": {k: item["data"].get(k) for k in ("status", "name", "reason")
                                  if k in item["data"]}}
                for item in group[-20:]
            ],
            "source": {"path": rel_log, "session_id": session_id},
        }
        draft = RecordDraft(
            entity_type="subagent",
            canonical_id=subagent_id,
            payload=payload,
            title=f"subagent {payload['name']} ({subagent_id})",
            content_text=f"{payload['name']} {subagent_id} {status}",
            status=status,
            source_system="sessions",
            source_ref=rel_log,
            source_version="session.v1",
            created_at=to_epoch(first.get("ts")),
            updated_at=to_epoch(last.get("ts")),
            provenance=[{
                "ref_type": "file", "ref": f"{rel_log}#L{group[0]['line_no']}", "sha256": log_sha,
                "version": "session.v1",
                "detail": {"kind": "subagent_lifecycle", "path": str(log_path),
                           "line": group[0]["line_no"], "subagent_id": subagent_id},
            }],
        )
        rid = self._upsert(draft)
        if rid:
            self._edge(rid, session_rid, "belongs_to")

    # -- standalone subagent records (native subagent runtime) ------------
    def _import_subagent_records(self) -> None:
        base = self.workspace / "state" / "subagents"
        if not base.is_dir():
            return
        files = sorted(
            [p for p in base.rglob("*") if p.is_file() and p.suffix in {".json", ".jsonl"}],
            key=lambda p: str(p),
        )[:MAX_SUBAGENT_FILES]
        records: list[tuple[dict[str, Any], Path, int | None]] = []
        for path in files:
            if path.name in {"index.json", "registry.json"}:
                continue
            if path.suffix == ".jsonl":
                for line_no, _offset, obj in _iter_jsonl(path, max_lines=50_000):
                    records.append((obj, path, line_no))
            else:
                try:
                    obj = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    self._skip("subagents", path, f"invalid json: {exc}")
                    continue
                if isinstance(obj, list):
                    for item in obj:
                        if isinstance(item, dict):
                            records.append((item, path, None))
                elif isinstance(obj, dict):
                    if isinstance(obj.get("subagents"), list):
                        for item in obj["subagents"]:
                            if isinstance(item, dict):
                                records.append((item, path, None))
                    else:
                        records.append((obj, path, None))
        for obj, path, line_no in records:
            sub_id = str(obj.get("subagent_id") or obj.get("id") or "").strip()
            if not sub_id:
                continue
            status = str(obj.get("status") or obj.get("state") or "unknown")
            parent_session = str(obj.get("parent_session_id") or obj.get("session_id") or "")
            parent_turn = str(obj.get("parent_turn_id") or obj.get("turn_id") or "")
            name = str(obj.get("name") or obj.get("role") or sub_id)
            payload = dict(obj)
            payload.update({
                "subagent_id": sub_id,
                "status": status,
                "parent_session_id": parent_session,
                "parent_turn_id": parent_turn,
                "name": name,
                "source": {"path": _rel(path, self.workspace), "line": line_no},
            })
            sha = _file_sha256(path)
            rel = _rel(path, self.workspace)
            draft = RecordDraft(
                entity_type="subagent",
                canonical_id=sub_id,
                payload=payload,
                title=f"subagent {name} ({sub_id})",
                content_text=json.dumps(
                    {k: obj.get(k) for k in ("name", "task", "prompt", "goal", "result", "status")
                     if k in obj}, ensure_ascii=False, default=str,
                )[:3000],
                status=status,
                source_system="subagents",
                source_ref=rel + (f"#L{line_no}" if line_no else ""),
                source_version=str(obj.get("schema_version") or obj.get("v") or "v1"),
                created_at=to_epoch(obj.get("created_at") or obj.get("spawned_at")),
                updated_at=to_epoch(obj.get("updated_at") or obj.get("finished_at")),
                provenance=[{
                    "ref_type": "file", "ref": rel + (f"#L{line_no}" if line_no else ""),
                    "sha256": sha, "version": "v1",
                    "detail": {"kind": "subagent_record", "path": str(path), "line": line_no},
                }],
            )
            rid = self._upsert(draft)
            if rid and parent_session:
                self._edge(rid, f"session:{parent_session}", "belongs_to")
            if rid and parent_turn:
                self._turn_index.setdefault(parent_turn, parent_session)

    # -- jobs -------------------------------------------------------------
    def _job_db_paths(self) -> list[Path]:
        paths: list[Path] = []
        legacy = self.workspace / "jobs.db"
        if legacy.is_file():
            paths.append(legacy)
        runtime = self.workspace / "state" / "runtime"
        if runtime.is_dir():
            paths.extend(sorted(runtime.glob("*/jobs.db")))
        return paths

    def _import_jobs(self) -> None:
        for db_path in self._job_db_paths():
            rel = _rel(db_path, self.workspace)
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
            except sqlite3.Error as exc:
                self._skip("jobs", db_path, f"cannot open sqlite: {exc}")
                continue
            try:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "jobs" not in tables:
                    self._skip("jobs", db_path, "no jobs table")
                    continue
                schema_version = ""
                if "schema_meta" in tables:
                    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
                    schema_version = str(row[0]) if row else ""
                db_sha = _file_sha256(db_path)
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ?",
                    (MAX_JOBS,),
                ).fetchall()
            except sqlite3.Error as exc:
                self._skip("jobs", db_path, f"jobs read failed: {exc}")
                continue
            finally:
                try:
                    conn.close()
                except Exception:  # pragma: no cover
                    pass
            for row in rows:
                rowd = dict(row)
                job_id = str(rowd.get("job_id") or "")
                if not job_id:
                    continue
                metadata = _maybe_json(rowd.get("metadata_json"))
                intent_contract = _maybe_json(rowd.get("intent_contract_json"))
                attachments = _maybe_json(rowd.get("attachments_json"))
                completed = _maybe_json(rowd.get("completed_event_ids_json"))
                request = str(rowd.get("request") or "")
                title = str(rowd.get("title") or "") or request[:80]
                payload = {
                    "job_id": job_id,
                    "project_id": rowd.get("project_id"),
                    "title": title,
                    "request": request,
                    "route": rowd.get("route"),
                    "channel": rowd.get("channel"),
                    "flow_id": rowd.get("flow_id"),
                    "flow_type": rowd.get("flow_type"),
                    "status": rowd.get("status"),
                    "error": rowd.get("error") or "",
                    "priority": rowd.get("priority"),
                    "created_at": rowd.get("created_at"),
                    "updated_at": rowd.get("updated_at"),
                    "started_at": rowd.get("started_at"),
                    "finished_at": rowd.get("finished_at"),
                    "message_id": rowd.get("message_id") or "",
                    "root_event_id": rowd.get("root_event_id") or "",
                    "completed_event_ids": completed if isinstance(completed, list) else [],
                    "metadata": metadata if isinstance(metadata, dict) else {},
                    "intent_contract": intent_contract if isinstance(intent_contract, dict) else {},
                    "attachments": attachments if isinstance(attachments, list) else [],
                    "source": {"db": rel, "table": "jobs", "row": job_id},
                }
                content_text = " ".join(part for part in (title, request, str(rowd.get("error") or "")) if part)[:4000]
                draft = RecordDraft(
                    entity_type="job",
                    canonical_id=job_id,
                    payload=payload,
                    title=title,
                    content_text=content_text,
                    status=str(rowd.get("status") or ""),
                    source_system="jobs",
                    source_ref=f"{rel}#jobs/{job_id}",
                    source_version=schema_version or "unknown",
                    created_at=to_epoch(rowd.get("created_at")),
                    updated_at=to_epoch(rowd.get("finished_at") or rowd.get("updated_at")),
                    provenance=[{
                        "ref_type": "sqlite", "ref": f"{rel}#jobs/{job_id}",
                        "sha256": sha256_json(rowd), "version": schema_version or "unknown",
                        "detail": {"kind": "job_row", "db": str(db_path), "table": "jobs",
                                   "row_key": job_id, "db_sha256": db_sha},
                    }],
                )
                rid = self._upsert(draft)
                if rid is None:
                    continue
                meta = metadata if isinstance(metadata, dict) else {}
                session_id = str(meta.get("session_id") or meta.get("session") or "")
                if session_id:
                    self._edge(rid, f"session:{session_id}", "belongs_to")
                message_id = str(rowd.get("message_id") or "")
                if message_id:
                    self._edge(rid, f"message:{message_id}", "triggered_by")
                subagent_id = str(meta.get("subagent_id") or "")
                if subagent_id:
                    self._edge(rid, f"subagent:{subagent_id}", "belongs_to")

    # -- approvals --------------------------------------------------------
    def _import_approvals(self) -> None:
        candidates = [
            self.workspace / "state" / "web" / "approvals.json",
            self.workspace / "state" / "approvals.json",
        ]
        for path in candidates:
            if not path.is_file():
                continue
            rel = _rel(path, self.workspace)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self._skip("approvals", path, f"invalid json: {exc}")
                continue
            rows = data.get("approvals") if isinstance(data, dict) else data
            if not isinstance(rows, list):
                self._skip("approvals", path, "no approvals list")
                continue
            sha = _file_sha256(path)
            for idx, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                approval_id = str(row.get("approval_id") or f"{path.stem}:{idx}")
                tool = str(row.get("tool") or "")
                status = str(row.get("status") or "pending")
                call_id = str(row.get("call_id") or "")
                turn_id = str(row.get("turn_id") or "")
                session_id = str(row.get("session_id") or self._turn_index.get(turn_id, ""))
                payload = {
                    "approval_id": approval_id,
                    "tool": tool,
                    "call_id": call_id,
                    "turn_id": turn_id,
                    "session_id": session_id,
                    "status": status,
                    "created_at": row.get("created_at"),
                    "decided_at": row.get("decided_at"),
                    "expires_at": row.get("expires_at"),
                    "timeout_seconds": row.get("timeout_seconds"),
                    "decided_by": row.get("decided_by") or "",
                    "arguments": row.get("arguments"),
                    "preview": row.get("preview") or "",
                    "reason": row.get("reason") or "",
                    "source": {"path": rel, "row": idx},
                }
                draft = RecordDraft(
                    entity_type="approval",
                    canonical_id=approval_id,
                    payload=payload,
                    title=f"approval {tool} ({status})",
                    content_text=f"{tool} {status} {row.get('preview') or ''}"[:2000],
                    status=status,
                    source_system="approvals",
                    source_ref=f"{rel}#{approval_id}",
                    source_version=str(data.get("version") or 1) if isinstance(data, dict) else "1",
                    created_at=to_epoch(row.get("created_at")),
                    updated_at=to_epoch(row.get("decided_at") or row.get("created_at")),
                    provenance=[{
                        "ref_type": "file", "ref": f"{rel}#{approval_id}", "sha256": sha,
                        "version": "approvals.json",
                        "detail": {"kind": "approval_record", "path": str(path), "row": idx},
                    }],
                )
                rid = self._upsert(draft)
                if rid is None:
                    continue
                if call_id and call_id in self._call_index:
                    self._edge(rid, f"tool_call:{call_id}", "approves")
                if session_id:
                    self._edge(rid, f"session:{session_id}", "belongs_to")

    # -- claims / verdicts ------------------------------------------------
    def _claim(self, claim_id: str, *, text: str, title: str = "", status: str = "recorded",
               source_system: str, source_ref: str, source_version: str = "",
               payload_extra: Mapping[str, Any] | None = None,
               created_at: float | None = None,
               provenance: list[dict[str, Any]] | None = None) -> str | None:
        claim_id = str(claim_id or "").strip()
        if not claim_id:
            return None
        payload = {"claim_id": claim_id, "text": text, "status": status,
                   "source_system": source_system}
        payload.update(dict(payload_extra or {}))
        draft = RecordDraft(
            entity_type="claim",
            canonical_id=claim_id,
            payload=payload,
            title=title or text[:80],
            content_text=text[:4000],
            status=status,
            source_system=source_system,
            source_ref=source_ref,
            source_version=source_version,
            created_at=created_at,
            updated_at=created_at,
            provenance=provenance or [],
        )
        rid = self._upsert(draft)
        if rid:
            self._claim_ids.add(rid)
        return rid

    def _verdict(
        self,
        verdict_id: str,
        *,
        claim_id: str,
        verdict: str,
        reasons: Sequence[str],
        evidence_refs: Sequence[str],
        checks: Any = None,
        source_system: str,
        source_ref: str,
        source_version: str = "",
        created_at: float | None = None,
        payload_extra: Mapping[str, Any] | None = None,
        provenance: list[dict[str, Any]] | None = None,
    ) -> str | None:
        verdict_id = str(verdict_id or "").strip()
        if not verdict_id:
            return None
        payload: dict[str, Any] = {
            "verdict_id": verdict_id,
            "claim_id": claim_id,
            "verdict": verdict,
            "reasons": [str(r) for r in reasons if str(r)][:20],
            "evidence_refs": [str(r) for r in evidence_refs if str(r)][:40],
            "checks": checks if isinstance(checks, (list, dict)) else [],
            "source_system": source_system,
        }
        payload.update(dict(payload_extra or {}))
        draft = RecordDraft(
            entity_type="verdict",
            canonical_id=verdict_id,
            payload=payload,
            title=f"verdict {verdict} for {claim_id or '?'}",
            content_text=" ".join([verdict, claim_id, *[str(r) for r in reasons[:5]]])[:2000],
            status=str(verdict),
            source_system=source_system,
            source_ref=source_ref,
            source_version=source_version,
            created_at=created_at,
            updated_at=created_at,
            provenance=provenance or [],
        )
        rid = self._upsert(draft)
        if rid and claim_id:
            self._edge(rid, f"claim:{claim_id}", "belongs_to")
        return rid

    def _import_evidence_gate(self) -> None:
        paths = [
            self.workspace / "state" / "evidence_gate" / "ledger.jsonl",
            self.workspace / "state" / "evidence_gate" / "events.jsonl",
        ]
        for path in paths:
            if not path.is_file():
                continue
            rel = _rel(path, self.workspace)
            sha = _file_sha256(path)
            for line_no, byte_offset, entry in _iter_jsonl(path, max_lines=MAX_LEDGER_LINES):
                kind = str(entry.get("kind") or entry.get("type") or "")
                if not kind or "evidence" not in kind and "promotion" not in kind:
                    continue
                subject = str(entry.get("subject_id") or entry.get("candidate_id") or "").strip()
                entry_id = str(entry.get("entry_id") or entry.get("event_id")
                               or f"{kind}:{subject}:{line_no}")
                verdict = str(entry.get("verdict") or "").strip()
                recorded_at = entry.get("recorded_at") or entry.get("at")
                created = to_epoch(recorded_at)
                prov = [{
                    "ref_type": "file", "ref": f"{rel}#L{line_no}", "sha256": sha,
                    "version": "evidence_gate",
                    "detail": {"kind": "evidence_gate_entry", "path": str(path),
                               "line": line_no, "byte_offset": byte_offset,
                               "entry_kind": kind},
                }]
                refs = entry.get("evidence_refs") if isinstance(entry.get("evidence_refs"), list) else []
                if subject and "verdict" in kind:
                    # Verdict entries do not carry claim prose; only create the
                    # claim stub if no evidence.recorded entry created it already.
                    if self.store.get_record(f"claim:{subject}") is None:
                        self._claim(
                            subject,
                            text=f"evidence subject {subject}",
                            status="recorded",
                            source_system="evidence_gate",
                            source_ref=rel,
                            source_version="evidence_gate",
                            created_at=created,
                            payload_extra={"subject_id": subject,
                                           "candidate_id": entry.get("candidate_id") or "",
                                           "entry_id": entry_id, "kind": kind},
                            provenance=prov,
                        )
                elif subject:
                    claim_text = str(entry.get("summary") or entry.get("claim") or "")
                    if not claim_text:
                        claim_text = f"evidence subject {subject}"
                    self._claim(
                        subject,
                        text=claim_text,
                        status=verdict or "recorded",
                        source_system="evidence_gate",
                        source_ref=rel,
                        source_version="evidence_gate",
                        created_at=created,
                        payload_extra={
                            "subject_id": subject,
                            "candidate_id": entry.get("candidate_id") or "",
                            "mode": entry.get("mode") or "",
                            "contract_sha256": entry.get("contract_sha256") or "",
                            "checks_digest": entry.get("checks_digest") or "",
                            "evidence_refs": [str(r) for r in refs][:40],
                            "entry_id": entry_id,
                            "kind": kind,
                        },
                        provenance=prov,
                    )
                if verdict and subject:
                    self._verdict(
                        entry_id,
                        claim_id=subject,
                        verdict=verdict,
                        reasons=[str(entry.get("reason") or entry.get("summary") or "")],
                        evidence_refs=[str(r) for r in refs],
                        checks=entry.get("checks"),
                        source_system="evidence_gate",
                        source_ref=rel,
                        source_version="evidence_gate",
                        created_at=created,
                        payload_extra={
                            "gate_kind": kind,
                            "mode": entry.get("mode") or "",
                            "contract_sha256": entry.get("contract_sha256") or "",
                            "checks_digest": entry.get("checks_digest") or "",
                            "dirty_arm": bool(entry.get("dirty_arm")),
                        },
                        provenance=prov,
                    )

    def _import_evolution_decisions(self) -> None:
        base = self.workspace / "state" / "evolution" / "decisions"
        if not base.is_dir():
            return
        for path in sorted(base.glob("*.json"))[:5000]:
            rel = _rel(path, self.workspace)
            try:
                decision = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self._skip("claims", path, f"invalid json: {exc}")
                continue
            if not isinstance(decision, dict):
                continue
            candidate = str(decision.get("candidate_id") or path.stem)
            verdict_value = str(decision.get("decision") or "inconclusive")
            created = to_epoch(decision.get("created_at"))
            sha = _file_sha256(path)
            prov = [{
                "ref_type": "file", "ref": rel, "sha256": sha, "version": "promotion_decision",
                "detail": {"kind": "evolution_decision", "path": str(path)},
            }]
            self._claim(
                candidate,
                text=str(decision.get("notes") or f"candidate {candidate}"),
                status="candidate",
                source_system="evolution_decisions",
                source_ref=rel,
                source_version="promotion_decision",
                created_at=created,
                payload_extra={"candidate_id": candidate, "decision": verdict_value},
                provenance=prov,
            )
            reasons = decision.get("reasons") if isinstance(decision.get("reasons"), list) else []
            refs = decision.get("evidence_ids") if isinstance(decision.get("evidence_ids"), list) else []
            self._verdict(
                f"decision:{candidate}",
                claim_id=candidate,
                verdict=verdict_value,
                reasons=[str(r) for r in reasons],
                evidence_refs=[str(r) for r in refs],
                checks=decision.get("checks"),
                source_system="evolution_decisions",
                source_ref=rel,
                source_version="promotion_decision",
                created_at=created,
                payload_extra={"candidate_id": candidate, "decision": verdict_value},
                provenance=prov,
            )

    def _import_evolution_ledger(self) -> None:
        path = self.workspace / "state" / "evolution" / "ledger.jsonl"
        if not path.is_file():
            return
        rel = _rel(path, self.workspace)
        sha = _file_sha256(path)
        for line_no, byte_offset, entry in _iter_jsonl(path, max_lines=MAX_LEDGER_LINES):
            etype = str(entry.get("event_type") or entry.get("type") or "")
            payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
            if etype != "evolution.counterfactual" and not (
                payload.get("claim_id") and payload.get("verdict")
            ):
                continue
            claim_id = str(payload.get("claim_id") or entry.get("subject_id") or "").strip()
            if not claim_id:
                continue
            verdict_value = str(payload.get("verdict") or "inconclusive")
            created = to_epoch(entry.get("created_at") or entry.get("at"))
            claim_obj = payload.get("claim")
            claim_text = (
                str(claim_obj.get("hypothesis") or claim_obj.get("name") or claim_id)
                if isinstance(claim_obj, Mapping) else str(claim_obj or f"claim {claim_id}")
            )
            prov = [{
                "ref_type": "file", "ref": f"{rel}#L{line_no}", "sha256": sha,
                "version": "evolution_ledger",
                "detail": {"kind": "counterfactual_label", "path": str(path),
                           "line": line_no, "byte_offset": byte_offset},
            }]
            self._claim(
                claim_id,
                text=claim_text,
                status="counterfactual",
                source_system="evolution_ledger",
                source_ref=rel,
                source_version="evolution_ledger",
                created_at=created,
                payload_extra={
                    "claim_id": claim_id,
                    "failure_class": payload.get("failure_class") or "",
                    "metric": payload.get("metric") or {},
                    "hypothesis": (payload.get("claim") or {}).get("hypothesis")
                    if isinstance(payload.get("claim"), dict) else "",
                },
                provenance=prov,
            )
            verdict_id = str(entry.get("event_hash") or f"cf:{claim_id}:{line_no}")
            self._verdict(
                verdict_id,
                claim_id=claim_id,
                verdict=verdict_value,
                reasons=[str(payload.get("reason") or "")],
                evidence_refs=payload.get("evidence_refs") if isinstance(payload.get("evidence_refs"), list) else [],
                checks=payload.get("arms"),
                source_system="evolution_ledger",
                source_ref=rel,
                source_version="evolution_ledger",
                created_at=created,
                payload_extra={
                    "claim_id": claim_id,
                    "effect": payload.get("effect") or {},
                    "contract_sha256": payload.get("contract_sha256") or "",
                    "cost": payload.get("cost") or {},
                },
                provenance=prov,
            )

    def _import_commitments(self) -> None:
        base = self.workspace / "state" / "commitments"
        if not base.is_dir():
            return
        for bet_path in sorted(base.glob("*/*/bet.json"))[:5000]:
            rel = _rel(bet_path, self.workspace)
            try:
                bet = json.loads(bet_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self._skip("claims", bet_path, f"invalid json: {exc}")
                continue
            if not isinstance(bet, dict):
                continue
            bet_id = str(bet.get("bet_id") or bet_path.parent.name)
            question = str(bet.get("question") or f"commitment bet {bet_id}")
            created = to_epoch(bet.get("created_at"))
            sha = _file_sha256(bet_path)
            prov = [{
                "ref_type": "file", "ref": rel, "sha256": sha, "version": str(bet.get("schema_version") or ""),
                "detail": {"kind": "commitment_bet", "path": str(bet_path), "bet_id": bet_id},
            }]
            self._claim(
                bet_id,
                text=question,
                title=question[:80],
                status=str(bet.get("status") or "frozen"),
                source_system="commitments",
                source_ref=rel,
                source_version=str(bet.get("schema_version") or ""),
                created_at=created,
                payload_extra={
                    "bet_id": bet_id,
                    "run_id": bet.get("run_id") or "",
                    "project_id": bet.get("project_id") or "",
                    "environment": bet.get("environment") or "",
                    "expected_effects": bet.get("expected_effects") or [],
                    "falsification_conditions": bet.get("falsification_conditions") or [],
                    "selected_action": bet.get("selected_action") or "",
                    "treatment": bet.get("treatment") or "",
                    "budget": bet.get("budget") or {},
                },
                provenance=prov,
            )
            for stl_path in sorted((bet_path.parent / "settlement").glob("*.json"))[:20] if (bet_path.parent / "settlement").is_dir() else []:
                stl_rel = _rel(stl_path, self.workspace)
                try:
                    stl = json.loads(stl_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    self._skip("claims", stl_path, f"invalid json: {exc}")
                    continue
                if not isinstance(stl, dict):
                    continue
                stl_id = str(stl.get("settlement_id") or f"settlement:{bet_id}")
                stl_sha = _file_sha256(stl_path)
                stl_prov = [{
                    "ref_type": "file", "ref": stl_rel, "sha256": stl_sha,
                    "version": str(stl.get("schema_version") or ""),
                    "detail": {"kind": "commitment_settlement", "path": str(stl_path),
                               "bet_id": bet_id, "settlement_id": stl_id},
                }]
                comparison = stl.get("comparison") if isinstance(stl.get("comparison"), dict) else {}
                self._verdict(
                    stl_id,
                    claim_id=bet_id,
                    verdict=str(stl.get("settlement_class") or "inconclusive"),
                    reasons=[
                        f"improvement_over_baseline={stl.get('improvement_over_baseline')}",
                        f"expectations_met={stl.get('expectations_met')}",
                        f"publish_eligible={stl.get('publish_eligible')}",
                        *[str(x) for x in (stl.get("publish_blockers") or []) if str(x)],
                    ],
                    evidence_refs=[stl_rel, rel],
                    checks=stl.get("expectation_outcomes"),
                    source_system="commitments",
                    source_ref=stl_rel,
                    source_version=str(stl.get("schema_version") or ""),
                    created_at=to_epoch(stl.get("created_at")),
                    payload_extra={
                        "bet_id": bet_id,
                        "settlement_id": stl_id,
                        "settlement_class": stl.get("settlement_class") or "",
                        "environment": stl.get("environment") or "",
                        "improvement_observed": stl.get("improvement_observed"),
                        "improvement_over_baseline": stl.get("improvement_over_baseline"),
                        "expectations_met": stl.get("expectations_met"),
                        "publish_eligible": stl.get("publish_eligible"),
                        "publish_blockers": stl.get("publish_blockers") or [],
                        "new_regressions": stl.get("new_regressions") or [],
                        "pre_existing_failures": stl.get("pre_existing_failures") or [],
                        "comparison": {k: comparison.get(k) for k in (
                            "baseline_value", "candidate_value", "delta", "matched",
                            "mismatch_reasons", "environment_identical",
                        ) if k in comparison},
                    },
                    provenance=stl_prov,
                )

    def _import_source_claims(self) -> None:
        paths: list[Path] = []
        runtime = self.workspace / "state" / "runtime"
        if runtime.is_dir():
            paths.extend(sorted(runtime.glob("*/sources.db")))
        for path in paths[:50]:
            rel = _rel(path, self.workspace)
            try:
                conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "source_claims" not in tables:
                    conn.close()
                    continue
                rows = conn.execute("SELECT * FROM source_claims ORDER BY claim_id LIMIT 10000").fetchall()
                conn.close()
            except sqlite3.Error as exc:
                self._skip("claims", path, f"sources.db read failed: {exc}")
                continue
            db_sha = _file_sha256(path)
            for row in rows:
                rowd = dict(row)
                claim_id = f"source_claim:{rowd.get('claim_id')}"
                self._claim(
                    claim_id,
                    text=str(rowd.get("claim") or ""),
                    status="adopted" if rowd.get("adopted") else "extracted",
                    source_system="sources",
                    source_ref=f"{rel}#source_claims/{rowd.get('claim_id')}",
                    source_version="sources.db",
                    created_at=to_epoch(rowd.get("created_at")),
                    payload_extra={
                        "source_id": rowd.get("source_id"),
                        "evidence_locator": rowd.get("evidence_locator"),
                        "adopted": bool(rowd.get("adopted")),
                    },
                    provenance=[{
                        "ref_type": "sqlite", "ref": f"{rel}#source_claims/{rowd.get('claim_id')}",
                        "sha256": sha256_json(rowd), "version": "sources.db",
                        "detail": {"kind": "source_claim", "db": str(path),
                                   "row_key": rowd.get("claim_id"), "db_sha256": db_sha},
                    }],
                )

    # -- eval runs --------------------------------------------------------
    def _import_eval_runs(self) -> None:
        runs_dir = self.workspace / "state" / "eval_platform" / "runs"
        if not runs_dir.is_dir():
            return
        for path in sorted(runs_dir.glob("*/result.json")):
            rel = _rel(path, self.workspace)
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self._skip("evaluations", path, f"invalid json: {exc}")
                continue
            if not isinstance(result, dict):
                continue
            run_id = str(result.get("run_id") or path.parent.name)
            suite_id = str(result.get("suite_id") or "")
            version = str(result.get("suite_version") or "")
            summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
            passed = int(summary.get("passed") or 0)
            total = int(summary.get("total") or 0)
            failed = int(summary.get("failed") or 0)
            pass_rate = float(summary.get("pass_rate") if summary.get("pass_rate") is not None
                              else (passed / total if total else 0.0))
            status = "passed" if total and failed == 0 else "failed"
            sha = _file_sha256(path)
            payload = {
                "run_id": run_id,
                "suite_id": suite_id,
                "suite_version": version,
                "suite_digest": result.get("suite_digest") or "",
                "checks_digest": result.get("checks_digest") or "",
                "status": status,
                "summary": summary,
                "pass_rate": pass_rate,
                "total": total,
                "passed": passed,
                "failed": failed,
                "duration_ms": result.get("duration_ms"),
                "cost": result.get("cost") or {},
                "created_at": result.get("created_at"),
                "checks": result.get("checks") or [],
                "gate": result.get("gate") or {},
                "source": {"path": rel},
            }
            draft = RecordDraft(
                entity_type="eval_result",
                canonical_id=run_id,
                payload=payload,
                title=f"{suite_id}@{version} · {run_id}",
                content_text=f"{suite_id}@{version} pass_rate={pass_rate:.3f} status={status} "
                             + " ".join(str(c.get('check_id') or '') for c in (result.get("checks") or [])[:20]),
                status=status,
                source_system="eval_platform",
                source_ref=rel,
                source_version=str(result.get("schema_version") or "eval_platform/v1"),
                created_at=to_epoch(result.get("created_at")),
                updated_at=to_epoch(result.get("finished_at") or result.get("created_at")),
                provenance=[{
                    "ref_type": "file", "ref": rel, "sha256": sha,
                    "version": str(result.get("schema_version") or "eval_platform/v1"),
                    "detail": {"kind": "eval_run_result", "path": str(path), "run_id": run_id,
                               "suite_id": suite_id, "suite_version": version},
                }],
            )
            self._upsert(draft)

    # -- artifacts --------------------------------------------------------
    def _artifact_dbs(self) -> list[Path]:
        paths: list[Path] = []
        runtime = self.workspace / "state" / "runtime"
        if runtime.is_dir():
            paths.extend(sorted(runtime.glob("*/artifacts.db")))
        root_db = self.workspace / "state" / "artifacts.db"
        if root_db.is_file():
            paths.append(root_db)
        return paths

    def _import_artifacts(self) -> None:
        for db_path in self._artifact_dbs():
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "artifacts" not in tables:
                    conn.close()
                    continue
                rows = conn.execute("SELECT * FROM artifacts ORDER BY created_at LIMIT ?",
                                    (MAX_ARTIFACTS,)).fetchall()
                conn.close()
            except sqlite3.Error as exc:
                self._skip("artifacts", db_path, f"artifacts.db read failed: {exc}")
                continue
            for row in rows:
                rowd = dict(row)
                artifact_id = str(rowd.get("artifact_id") or "")
                path = str(rowd.get("path") or "")
                if not artifact_id or not path:
                    continue
                added = self.store.add_artifact({
                    **rowd,
                    "source_system": "runtime_artifacts",
                })
                if added:
                    self.report.artifacts_added += 1


def _maybe_json(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return {}
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# Generic JSONL / JSON bundle importer (export roundtrip + external feeds)
# ---------------------------------------------------------------------------


def import_bundle(
    store: DataStore,
    bundle: Mapping[str, Any],
    *,
    redact: bool = True,
    source_system: str = "",
) -> ImportReport:
    """Import an exported bundle (dict) into a store.  Idempotent."""
    report = ImportReport(imported_at=now_ts(), source="bundle")
    records = bundle.get("records") if isinstance(bundle.get("records"), list) else []
    edges = bundle.get("edges") if isinstance(bundle.get("edges"), list) else []
    provenance = bundle.get("provenance") if isinstance(bundle.get("provenance"), list) else []
    artifacts = bundle.get("artifacts") if isinstance(bundle.get("artifacts"), list) else []
    versions = bundle.get("versions") if isinstance(bundle.get("versions"), list) else []
    prov_by_record: dict[str, list[dict[str, Any]]] = {}
    for ref in provenance:
        if isinstance(ref, dict) and ref.get("record_id"):
            prov_by_record.setdefault(str(ref["record_id"]), []).append({
                "ref_type": ref.get("ref_type") or "source",
                "ref": ref.get("ref") or "",
                "sha256": ref.get("sha256") or "",
                "version": ref.get("version") or "",
                "detail": ref.get("detail") if isinstance(ref.get("detail"), dict) else {},
            })
    for raw in records:
        if not isinstance(raw, dict):
            report.skipped.append({"group": "bundle", "reason": "record is not an object"})
            continue
        entity_type = str(raw.get("entity_type") or "")
        canonical_id = str(raw.get("canonical_id") or "")
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        draft = RecordDraft(
            entity_type=entity_type,
            canonical_id=canonical_id,
            payload=payload,
            title=str(raw.get("title") or ""),
            content_text=str(raw.get("content_text") or ""),
            status=str(raw.get("status") or ""),
            source_system=str(raw.get("source_system") or source_system or "bundle"),
            source_ref=str(raw.get("source_ref") or ""),
            source_version=str(raw.get("source_version") or ""),
            created_at=to_epoch(raw.get("created_at")),
            updated_at=to_epoch(raw.get("updated_at")),
            version=int(raw.get("version") or 0),
            redacted=bool(raw.get("redacted")),
            provenance=prov_by_record.get(str(raw.get("record_id") or ""), []),
        )
        try:
            _rid, outcome, _v = store.upsert_record(draft, redact=redact)
        except Exception as exc:  # noqa: BLE001
            report.skipped.append({"group": "bundle", "record": raw.get("record_id"),
                                   "reason": f"invalid record: {exc}"})
            continue
        if outcome == "created":
            report.records_created += 1
        elif outcome == "updated":
            report.records_updated += 1
        else:
            report.records_unchanged += 1
        report.by_entity[entity_type] = report.by_entity.get(entity_type, 0) + 1

    # Seed historical versions after current rows exist.
    for ver in versions:
        if not isinstance(ver, dict):
            continue
        try:
            store.add_version(
                str(ver.get("record_id") or ""),
                int(ver.get("version") or 0),
                str(ver.get("sha256") or ""),
                ver.get("payload") if isinstance(ver.get("payload"), dict) else {},
                title=str(ver.get("title") or ""),
                content_text=str(ver.get("content_text") or ""),
            )
        except Exception:  # noqa: BLE001
            pass

    for edge in edges:
        if not isinstance(edge, dict):
            continue
        src, dst = str(edge.get("from") or ""), str(edge.get("to") or "")
        relation = str(edge.get("relation") or "belongs_to")
        if not src or not dst:
            continue
        if store.add_edge(src, dst, relation, require_endpoints=True):
            report.edges_added += 1
        elif store.has_edge(src, dst, relation):
            continue
        else:
            report.skipped.append({"group": "lineage", "source": src, "target": dst,
                                   "relation": relation, "reason": "endpoint not imported"})
    for art in artifacts:
        if not isinstance(art, dict):
            continue
        if store.add_artifact(art):
            report.artifacts_added += 1
    batch_id = f"imp_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    report.batch_id = batch_id
    store.record_import_batch(report, batch_id, "bundle", {"format": bundle.get("format") or ""})
    return report


def import_workspace(
    store: DataStore,
    *,
    redact: bool = True,
    groups: Sequence[str] | None = None,
) -> ImportReport:
    return WorkspaceImporter(store, redact=redact, groups=groups).run()


__all__ = ["IMPORT_GROUPS", "WorkspaceImporter", "import_bundle", "import_workspace"]
