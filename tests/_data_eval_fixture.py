"""Realistic temp-workspace fixture for the data/eval platform tests and evidence.

Builds the existing production formats (session JSONL v1, jobs SQLite queue,
approvals.json, subagent records, evidence gate ledger, evolution decisions /
counterfactual ledger, commitments, artifacts DB, sources DB) plus real
eval-platform runs, in a throwaway directory.  Nothing here touches the
production workspace.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_TS = 1796800000.0  # 2026-12-09T...Z, fixed for deterministic fixtures


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    return _write(path, "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n")


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ev(session_id: str, seq: int, ts: float, etype: str, data: dict[str, Any], *,
        turn_id: str | None = None, actor: str | None = None, parent_seq: int = 0) -> dict[str, Any]:
    row: dict[str, Any] = {
        "v": 1, "seq": seq, "ts": iso(ts), "session_id": session_id,
        "type": etype, "data": data,
    }
    if turn_id:
        row["turn_id"] = turn_id
    if actor:
        row["actor"] = actor
    if parent_seq:
        row["parent_seq"] = parent_seq
    return row


def _write_session(root: Path, session_id: str, title: str, events: list[dict[str, Any]], created: float) -> None:
    directory = root / "sessions" / session_id
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "header.json", json.dumps({
        "v": 1, "session_id": session_id, "created_at": iso(created), "model": "deepseek-flash",
        "title": title, "workspace": str(root), "app_version": "test",
    }, ensure_ascii=False, indent=2) + "\n")
    _jsonl(directory / "session.v1.jsonl", events)


def _write_jobs_db(root: Path) -> Path:
    from partner.index.job_repository import SCHEMA_BASE_SQL, SCHEMA_EXTENSION_INDEXES_SQL

    db_path = root / "state" / "runtime" / "demo_ws" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(SCHEMA_BASE_SQL)
        conn.executescript(SCHEMA_EXTENSION_INDEXES_SQL)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '3')")
        rows = [
            {
                "job_id": "job_demo_1", "project_id": "demo", "title": "Demo approval flow",
                "request": "请读取文件并写入汇总", "route": "project_iteration", "channel": "web",
                "sender_id": "web:local-operator:01", "sender_name": "本机管理员",
                "flow_id": "flow_demo_1", "flow_type": "project_iteration", "status": "completed",
                "created_at": BASE_TS + 1, "updated_at": BASE_TS + 8, "started_at": BASE_TS + 1.2,
                "finished_at": BASE_TS + 8, "message_id": "msg_user_1",
                "metadata_json": json.dumps({"session_id": "sess_demo0001"}),
                "intent_contract_json": json.dumps({"entry": "turn", "mode": "project_iteration"}),
                "completed_event_ids_json": json.dumps(["understand", "plan", "compose"]),
                "ready_event_ids_json": "[]", "suspended_flows_json": "[]", "attachments_json": "[]",
                "error": "", "root_event_id": "evt_demo_1",
            },
            {
                "job_id": "job_demo_2", "project_id": "demo", "title": "Demo subagent flow",
                "request": "请派生子 agent 处理子任务", "route": "project_iteration", "channel": "web",
                "sender_id": "web:local-operator:01", "sender_name": "本机管理员",
                "flow_id": "flow_demo_2", "flow_type": "project_iteration", "status": "failed",
                "created_at": BASE_TS + 20, "updated_at": BASE_TS + 35, "started_at": BASE_TS + 20.5,
                "finished_at": BASE_TS + 35, "message_id": "msg_user_2",
                "metadata_json": json.dumps({"session_id": "sess_demo0002"}),
                "intent_contract_json": json.dumps({"entry": "turn", "mode": "project_iteration"}),
                "completed_event_ids_json": "[]", "ready_event_ids_json": "[]",
                "suspended_flows_json": "[]", "attachments_json": "[]",
                "error": "subagent awaiting parent approval", "root_event_id": "evt_demo_2",
            },
        ]
        cols = list(rows[0].keys())
        for row in rows:
            conn.execute(
                f"INSERT INTO jobs({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [row[c] for c in cols],
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _write_approvals(root: Path) -> Path:
    path = root / "state" / "web" / "approvals.json"
    payload = {
        "version": 1,
        "updated_at": BASE_TS + 36,
        "approvals": [
            {
                "approval_id": "ap_demo_1", "tool": "fs_write", "call_id": "call_demo_write",
                "turn_id": "turn_1",
                "arguments": {"path": "out/summary.md", "content": "contact alice@example.com or 13800138000"},
                "preview": "fs_write out/summary.md (contact alice@example.com)",
                "created_at": BASE_TS + 2.0, "expires_at": BASE_TS + 122.0, "timeout_seconds": 120.0,
                "status": "approved", "decided_at": BASE_TS + 2.8, "decided_by": "本机管理员",
            },
            {
                "approval_id": "ap_demo_2", "tool": "shell", "call_id": "call_demo_shell",
                "turn_id": "turn_2",
                "arguments": {"command": "rm -rf /tmp/demo"},
                "preview": "shell rm -rf /tmp/demo",
                "created_at": BASE_TS + 21.0, "expires_at": BASE_TS + 141.0, "timeout_seconds": 120.0,
                "status": "rejected", "decided_at": BASE_TS + 21.6, "decided_by": "本机管理员",
            },
        ],
    }
    return _write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _write_sessions(root: Path) -> None:
    s1 = "sess_demo0001"
    _write_session(root, s1, "Demo approval flow", [
        _ev(s1, 1, BASE_TS, "session/created", {
            "title": "Demo approval flow", "model": "deepseek-flash",
            "workspace": str(root), "app_version": "test"}, actor="system"),
        _ev(s1, 2, BASE_TS + 0.1, "turn/started", {
            "message_id": "msg_user_1",
            "text": "请读取文件并写入汇总；api_key=sk-demo-secret-1234567890abcdef",
            "model": "deepseek-flash"}, turn_id="turn_1", actor="user"),
        _ev(s1, 3, BASE_TS + 0.11, "message/user", {
            "message_id": "msg_user_1",
            "text": "请读取文件并写入汇总；api_key=sk-demo-secret-1234567890abcdef"},
            turn_id="turn_1", actor="user"),
        _ev(s1, 4, BASE_TS + 1.0, "tool/call", {
            "call_id": "call_demo_ro", "tool": "fs_read",
            "arguments": {"path": "docs/report.md"}}, turn_id="turn_1", actor="assistant"),
        _ev(s1, 5, BASE_TS + 1.2, "tool/result", {
            "call_id": "call_demo_ro", "tool": "fs_read", "ok": True,
            "content": "report body", "duration_ms": 12}, turn_id="turn_1", actor="worker"),
        _ev(s1, 6, BASE_TS + 2.0, "tool/call", {
            "call_id": "call_demo_write", "tool": "fs_write",
            "arguments": {"path": "out/summary.md",
                          "content": "contact alice@example.com phone 13800138000"}},
            turn_id="turn_1", actor="assistant"),
        _ev(s1, 7, BASE_TS + 2.9, "tool/result", {
            "call_id": "call_demo_write", "tool": "fs_write", "ok": True,
            "content": "written", "duration_ms": 23}, turn_id="turn_1", actor="worker"),
        _ev(s1, 8, BASE_TS + 3.0, "work/step", {
            "job_id": "job_demo_1", "message_id": "msg_user_1",
            "label": "summarize", "step": 1, "detail": "write summary"}, turn_id="turn_1", actor="worker"),
        _ev(s1, 9, BASE_TS + 3.2, "message/assistant", {
            "message_id": "msg_assistant_1",
            "text": "已完成，联系人 alice@example.com，电话 13800138000。",
            "status": "done", "model": "deepseek-flash", "elapsed_seconds": 1.2,
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}}, turn_id="turn_1", actor="assistant"),
        _ev(s1, 10, BASE_TS + 3.3, "session/title", {"title": "Demo approval flow"}, actor="system"),
        _ev(s1, 11, BASE_TS + 3.4, "turn/ended", {"reason": "complete"}, turn_id="turn_1", actor="system"),
    ], created=BASE_TS)

    s2 = "sess_demo0002"
    _write_session(root, s2, "Demo subagent flow", [
        _ev(s2, 1, BASE_TS + 20, "session/created", {
            "title": "Demo subagent flow", "model": "deepseek-flash",
            "workspace": str(root), "app_version": "test"}, actor="system"),
        _ev(s2, 2, BASE_TS + 20.1, "turn/started", {
            "message_id": "msg_user_2", "text": "请派生子 agent 处理子任务",
            "model": "deepseek-flash"}, turn_id="turn_2", actor="user"),
        _ev(s2, 3, BASE_TS + 20.11, "message/user", {
            "message_id": "msg_user_2", "text": "请派生子 agent 处理子任务"},
            turn_id="turn_2", actor="user"),
        _ev(s2, 4, BASE_TS + 21.0, "tool/call", {
            "call_id": "call_demo_shell", "tool": "shell",
            "arguments": {"command": "rm -rf /tmp/demo"}}, turn_id="turn_2", actor="assistant"),
        _ev(s2, 5, BASE_TS + 21.1, "tool/result", {
            "call_id": "call_demo_shell", "tool": "shell", "ok": False,
            "error": "denied by policy: approval rejected", "duration_ms": 3},
            turn_id="turn_2", actor="worker"),
        _ev(s2, 6, BASE_TS + 21.2, "subagent/spawned", {
            "subagent_id": "sub_demo_1", "name": "worker-a", "task": "sort rows"},
            turn_id="turn_2", actor="assistant"),
        _ev(s2, 7, BASE_TS + 21.5, "subagent/waiting_parent_approval", {
            "subagent_id": "sub_demo_1", "name": "worker-a",
            "reason": "awaiting parent approval"}, turn_id="turn_2", actor="worker"),
        _ev(s2, 8, BASE_TS + 21.6, "message/assistant", {
            "message_id": "msg_assistant_2", "text": "子 agent 正在等待父审批。",
            "status": "done", "model": "deepseek-flash", "elapsed_seconds": 0.4},
            turn_id="turn_2", actor="assistant"),
        _ev(s2, 9, BASE_TS + 21.7, "turn/ended", {"reason": "complete"}, turn_id="turn_2", actor="system"),
    ], created=BASE_TS + 20)

    index = [
        {"session_id": s1, "title": "Demo approval flow", "created_at": iso(BASE_TS),
         "updated_at": iso(BASE_TS + 3.4), "model": "deepseek-flash", "last_seq": 11, "events": 11},
        {"session_id": s2, "title": "Demo subagent flow", "created_at": iso(BASE_TS + 20),
         "updated_at": iso(BASE_TS + 21.7), "model": "deepseek-flash", "last_seq": 9, "events": 9},
    ]
    _write(root / "sessions" / "index.json", json.dumps(index, ensure_ascii=False, indent=2) + "\n")


def _write_claims_sources(root: Path) -> None:
    ledger = root / "state" / "evidence_gate" / "ledger.jsonl"
    rows = [
        {
            "schema_version": 1, "recorded_at": iso(BASE_TS + 40),
            "subject_id": "experiment:experiment_demo", "candidate_id": "experiment:experiment_demo",
            "mode": "record_only", "contract_sha256": "a" * 64, "verdict": "inconclusive",
            "evidence_refs": ["share/mind/governance/experiments/experiment_demo.json"],
            "checks_digest": "b" * 64, "entry_id": "evg_demo_1", "kind": "evidence.recorded",
            "summary": "contract_completeness: contract schema incomplete/invalid",
        },
        {
            "schema_version": 1, "recorded_at": iso(BASE_TS + 41),
            "subject_id": "experiment:experiment_demo", "candidate_id": "experiment:experiment_demo",
            "mode": "record_only", "contract_sha256": "a" * 64, "verdict": "promote",
            "reason": "all deterministic checks passed",
            "evidence_refs": ["share/mind/governance/experiments/experiment_demo.json"],
            "checks_digest": "b" * 64, "entry_id": "evg_demo_2", "kind": "promotion.verdict",
            "summary": "promotion verdict promote",
        },
    ]
    _jsonl(ledger, rows)

    _write(root / "state" / "evolution" / "decisions" / "cand_demo.json", json.dumps({
        "candidate_id": "cand_demo", "decision": "promote",
        "checks": [{"name": "frozen_contracts", "ok": True}, {"name": "tests", "ok": True}],
        "reasons": [], "evidence_ids": ["evg_demo_1"], "created_at": iso(BASE_TS + 42),
        "notes": "demo candidate",
    }, ensure_ascii=False, indent=2) + "\n")

    evo_ledger = root / "state" / "evolution" / "ledger.jsonl"
    _jsonl(evo_ledger, [
        {"event_type": "evolution.other", "event_hash": "lh_other", "created_at": iso(BASE_TS + 30),
         "subject_id": "x", "payload": {"note": "ignored by importer"}},
        {"event_type": "evolution.counterfactual", "event_hash": "lh_demo_1",
         "created_at": iso(BASE_TS + 43), "subject_id": "claim_cf_demo",
         "payload": {
             "claim_id": "claim_cf_demo", "failure_class": "approval_gate",
             "claim": {"name": "approval gate", "arm": "A",
                       "hypothesis": "Explicit manual approval reduces unapproved writes",
                       "expected_direction": "lower"},
             "rival": {"name": "auto allow", "arm": "B",
                       "hypothesis": "Auto-allow does not change unapproved writes",
                       "expected_direction": "lower", "scope": ["partner/"]},
             "metric": {"name": "failure_rate", "direction": "lower_is_better", "unit": "ratio"},
             "arms": {"A": {"metric": 0.0}, "B": {"metric": 0.2}, "C": {"metric": 0.2}},
             "verdict": "supported", "reason": "claim arm failure rate lower",
             "effect": {"delta": -0.2}, "contract_sha256": "c" * 64,
             "cost": {"duration_seconds": 1.2, "model_calls": 0},
             "evidence_refs": ["state/commitments/run_demo/bet_demo/settlement/stl_demo.json"],
         }},
    ])

    bet_dir = root / "state" / "commitments" / "run_demo" / "bet_demo"
    _write(bet_dir / "bet.json", json.dumps({
        "schema_version": "commitment/2", "bet_id": "bet_demo", "run_id": "run_demo",
        "project_id": "demo", "question": "Does manual approval reduce unapproved writes?",
        "status": "settled", "environment": "isolated_sample",
        "created_at": iso(BASE_TS + 44), "expected_effects": [{"direction": "decrease"}],
        "falsification_conditions": ["candidate delta <= 0"], "selected_action": "enforce manual approval",
        "treatment": "manual_approval", "budget": {"action_budget": 4, "max_model_calls": 0},
    }, ensure_ascii=False, indent=2) + "\n")
    _write(bet_dir / "settlement" / "stl_demo.json", json.dumps({
        "schema_version": "commitment/2", "settlement_id": "stl_demo", "bet_id": "bet_demo",
        "settlement_class": "supported", "environment": "isolated_sample",
        "created_at": iso(BASE_TS + 45), "improvement_observed": True,
        "improvement_over_baseline": 0.2, "expectations_met": True, "publish_eligible": False,
        "publish_blockers": ["environment_not_publishable"],
        "new_regressions": [], "pre_existing_failures": [],
        "comparison": {"baseline_value": 0.3, "candidate_value": 0.1, "delta": 0.2,
                       "matched": True, "mismatch_reasons": [], "environment_identical": True},
        "expectation_outcomes": [{"name": "improvement", "baseline_satisfied": True}],
    }, ensure_ascii=False, indent=2) + "\n")

    # sources.db (source_claims table from partner/index/source_repository.py)
    sources_db = root / "state" / "runtime" / "demo_ws" / "sources.db"
    conn = sqlite3.connect(str(sources_db))
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS sources (
            source_id TEXT PRIMARY KEY, source_type TEXT NOT NULL, source_uri TEXT NOT NULL,
            version TEXT, title TEXT, authors TEXT, license TEXT, downloaded_at REAL,
            raw_path TEXT, raw_sha256 TEXT, text_path TEXT, text_sha256 TEXT, parsed_at REAL,
            meta_json TEXT, UNIQUE (source_uri, version));
        CREATE TABLE IF NOT EXISTS source_claims (
            claim_id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
            claim TEXT NOT NULL, evidence_locator TEXT, adopted INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL);
        """)
        conn.execute(
            "INSERT INTO source_claims(claim_id, source_id, claim, evidence_locator, adopted, created_at) "
            "VALUES (1, 'src_demo_1', 'Manual approval lowers unapproved write rate.', 'sec:3', 1, ?)",
            (BASE_TS + 46,),
        )
        conn.commit()
    finally:
        conn.close()


def _write_subagent(root: Path) -> None:
    _write(root / "state" / "subagents" / "sub_demo_1.json", json.dumps({
        "schema_version": "subagent/v1", "subagent_id": "sub_demo_1", "name": "worker-a",
        "parent_session_id": "sess_demo0002", "parent_turn_id": "turn_2",
        "status": "waiting_parent_approval", "task": "sort rows",
        "created_at": iso(BASE_TS + 21.2), "updated_at": iso(BASE_TS + 21.5),
        "parent_approval": {"required": True, "status": "pending"},
    }, ensure_ascii=False, indent=2) + "\n")


def _write_artifacts(root: Path) -> Path:
    from partner.index.artifact_repository import SCHEMA_SQL

    art_file = root / "artifacts" / "demo_report.json"
    content = json.dumps({"summary": "demo report", "rows": 3}, ensure_ascii=False) + "\n"
    _write(art_file, content)
    sha = _sha_file(art_file)
    db_path = root / "state" / "runtime" / "demo_ws" / "artifacts.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '1')")
        conn.execute(
            "INSERT INTO artifacts(artifact_id, producer_event, job_id, flow_id, kind, purpose, "
            "path, byte_size, sha256, media_type, state, created_at, source_uri) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("artifact_demo_1", "compose", "job_demo_1", "flow_demo_1", "report", "demo report",
             str(art_file), art_file.stat().st_size, sha, "application/json", "present",
             BASE_TS + 6, ""),
        )
        conn.commit()
    finally:
        conn.close()
    return art_file


def build_workspace(root: Path, *, with_eval_runs: bool = True) -> dict[str, Any]:
    """Populate ``root`` with realistic stores and (optionally) eval runs."""
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    _write_sessions(root)
    jobs_db = _write_jobs_db(root)
    approvals = _write_approvals(root)
    _write_subagent(root)
    _write_claims_sources(root)
    artifact_file = _write_artifacts(root)
    info: dict[str, Any] = {
        "workspace": root,
        "sessions": ["sess_demo0001", "sess_demo0002"],
        "jobs": ["job_demo_1", "job_demo_2"],
        "messages": ["msg_user_1", "msg_assistant_1", "msg_user_2", "msg_assistant_2"],
        "tool_calls": ["call_demo_ro", "call_demo_write", "call_demo_shell"],
        "subagents": ["sub_demo_1"],
        "approvals": ["ap_demo_1", "ap_demo_2"],
        "claims": ["experiment:experiment_demo", "cand_demo", "claim_cf_demo", "bet_demo",
                   "source_claim:1"],
        "verdicts": ["evg_demo_1", "evg_demo_2", "decision:cand_demo", "lh_demo_1", "stl_demo"],
        "jobs_db": str(jobs_db),
        "approvals_path": str(approvals),
        "artifact_file": str(artifact_file),
        "eval_runs": [],
    }
    if with_eval_runs:
        from partner.eval_platform.service import EvalPlatform

        platform = EvalPlatform(root)
        run_v1 = platform.run("agent_contract", 1)["run"]
        run_v2 = platform.run("agent_contract", 2)["run"]
        info["eval_runs"] = [run_v1["run_id"], run_v2["run_id"]]
    return info


def build_clean_workspace(root: Path) -> Path:
    """Workspace WITHOUT eval runs (fast path for data-only tests)."""
    build_workspace(root, with_eval_runs=False)
    return Path(root).expanduser().resolve()


if __name__ == "__main__":  # pragma: no cover - manual demo helper
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/partner_data_eval_demo")
    print(json.dumps(build_workspace(target), ensure_ascii=False, indent=2, default=str))
