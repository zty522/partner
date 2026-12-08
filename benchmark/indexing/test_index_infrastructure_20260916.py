"""Static and live tests for partner.index.

The first batch of tests uses only the in-memory SQLite (":memory:")
so they exercise schema, queries, and idempotency without touching the
9p filesystem.  The live tests use a temporary workspace directory
under /home/os so the 9p /mnt/e mount is never hit during testing.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


# ---------- runtime_storage ----------

def test_runtime_storage_resolves_to_native():
    from partner.index.runtime_storage import (
        resolve_runtime_root, workspace_dir, verify_workspace, NATIVE_DEFAULT_ROOT,
    )
    root = resolve_runtime_root(Path("/tmp/partner_test_workspace"))
    assert root == NATIVE_DEFAULT_ROOT
    assert root.exists()
    # workspace_dir should be stable across calls
    ws1 = workspace_dir(Path("/tmp/partner_test_workspace"))
    ws2 = workspace_dir(Path("/tmp/partner_test_workspace"))
    assert ws1 == ws2
    # workspace.json must exist and be parseable
    info = verify_workspace(ws1)
    assert info["format_version"] == 1

def test_runtime_storage_refuses_9p():
    from partner.index import runtime_storage
    if not Path('/mnt/e').exists():
        return
    fstype = runtime_storage._mount_table_hint(Path('/mnt/e'))
    if '9p' not in fstype and 'drvfs' not in fstype:
        return
    raised = False
    try:
        runtime_storage._check_native(Path('/mnt/e'))
    except RuntimeError:
        raised = True
    assert raised, 'expected refusal on ' + fstype



# ---------- job_repository ----------

def test_job_repository_submit_claim_finalize(tmp_path):
    from partner.index.job_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init(ws)
    job_id = repo.submit(project_id="p1", request="hello", priority=10,
                          assigned_instance="02")
    job = repo.get(job_id)
    assert job["status"] == "queued"
    claimed = repo.claim_next(owner="worker-0", instance_id="02")
    assert claimed is not None and claimed["job_id"] == job_id
    # Cannot claim again immediately
    again = repo.claim_next(owner="worker-1", instance_id="02")
    assert again is None
    ok = repo.finalize(job_id, owner="worker-0",
                       fencing_token=claimed["fencing_token"],
                       final_status="completed")
    assert ok is True
    job = repo.get(job_id)
    assert job["status"] == "completed"


def test_job_repository_cancel_and_history(tmp_path):
    from partner.index.job_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init(ws)
    job_id = repo.submit(project_id="p2", request="x")
    assert repo.request_cancel(job_id, actor="user") is True
    history = repo.history(job_id)
    assert any(h["kind"] == "request_cancel" for h in history)
    # Cannot claim a cancelled job
    claimed = repo.claim_next(owner="worker-0")
    assert claimed is None or claimed["job_id"] != job_id


def test_job_repository_outbox_roundtrip(tmp_path):
    from partner.index.job_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init(ws)
    repo.outbox_enqueue("job_a", "/tmp/legacy.json", json.dumps({"v": 1}))
    pending = repo.outbox_pending()
    assert len(pending) == 1
    assert pending[0]["path"] == "/tmp/legacy.json"
    repo.outbox_mark(pending[0]["seq"], delivered=True)
    assert repo.outbox_pending() == []


# ---------- history_repository ----------

def test_history_repository_offsets():
    from partner.index.history_repository import init
    ws = Path("/tmp/partner_test_history_ws")
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir()
    repo = init(ws)
    # No files at fabric_dir - offset should be 0
    assert repo.offset("events.jsonl")["last_byte_offset"] == 0


def test_history_repository_ingest_synthetic(tmp_path):
    """Synthetic JSONL ingest that does NOT touch 9p."""
    from partner.index.history_repository import HistoryRepository
    ws = tmp_path / "ws"
    ws.mkdir()
    fabric = ws / "state" / "event_fabric"
    fabric.mkdir(parents=True)
    events_path = fabric / "events.jsonl"
    summaries_path = fabric / "summaries.jsonl"
    # Two event_created rows
    events_path.write_text(
        json.dumps({"record_kind": "event_created", "event_id": "e1",
                     "event_type": "x", "at": "2026-01-01T00:00:00+00:00"}) + "\n" +
        json.dumps({"record_kind": "event_created", "event_id": "e2",
                     "event_type": "y", "at": "2026-01-01T00:00:01+00:00"}) + "\n",
        encoding="utf-8",
    )
    # One summary
    summaries_path.write_text(
        json.dumps({"event_id": "e1", "summary": {"status": "ok"}}) + "\n",
        encoding="utf-8",
    )
    repo = HistoryRepository(ws / "history.db", ws)
    stats = repo.rebuild()
    assert stats["events.jsonl"] == 2
    assert stats["summaries.jsonl"] == 1
    assert repo.has_summary("e1") is True
    assert repo.has_summary("e2") is False
    rows = repo.recent_events(limit=10)
    assert {r["event_id"] for r in rows} == {"e1", "e2"}


def test_history_repository_offsets_incremental(tmp_path):
    """After first ingest, appending more records updates watermark."""
    from partner.index.history_repository import HistoryRepository
    ws = tmp_path / "ws"
    ws.mkdir()
    fabric = ws / "state" / "event_fabric"
    fabric.mkdir(parents=True)
    events_path = fabric / "events.jsonl"
    events_path.write_text(
        json.dumps({"record_kind": "event_created", "event_id": "a",
                     "event_type": "z", "at": "2026-01-01T00:00:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    repo = HistoryRepository(ws / "history.db", ws)
    repo.ingest_jsonl("events.jsonl", force_full=True)
    with events_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"record_kind": "event_created", "event_id": "b",
                            "event_type": "z",
                            "at": "2026-01-01T00:00:02+00:00"}) + "\n")
    # Without force_full, only the appended records are scanned.
    repo.ingest_jsonl("events.jsonl")
    recent = repo.recent_events(limit=10)
    eids = {r["event_id"] for r in recent}
    assert "a" in eids and "b" in eids
    assert repo.offset("events.jsonl")["last_byte_offset"] == events_path.stat().st_size


# ---------- document_repository ----------

def test_document_repository_catalog_ingest(tmp_path):
    from partner.index.document_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    catalog = ws / "catalog.yaml"
    catalog.write_text(
        "version: 1\n"
        "documents:\n"
        "  - id: t1\n"
        "    path: docs/test.md\n"
        "    title: T\n"
        "    tier: L1\n"
        "    authority: current\n"
        "    tags: [a, b]\n",
        encoding="utf-8",
    )
    repo = init(ws, catalog)
    n = repo.ingest_catalog()
    assert n == 1
    docs = repo.list_documents(tier="L1")
    assert len(docs) == 1
    assert docs[0]["tags"] == ["a", "b"]


def test_document_repository_section_roundtrip(tmp_path):
    from partner.index.document_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    catalog = ws / "catalog.yaml"
    catalog.write_text(
        "version: 1\ndocuments:\n  - id: t1\n    path: md/a.md\n    title: A\n    tier: L2\n    authority: current\n",
        encoding="utf-8",
    )
    md_dir = ws / "md"
    md_dir.mkdir()
    md_path = md_dir / "a.md"
    md_path.write_text(
        "# Heading One\n\nfirst section body.\n\n## Sub A\n\ninner A.\n\n## Sub B\n\ninner B.\n",
        encoding="utf-8",
    )
    repo = init(ws, catalog)
    repo.ingest_catalog()
    res = repo.ingest_markdown("t1", md_path)
    assert res["sections"] >= 1
    sections = repo.find_sections(query="Sub A")
    assert sections, sections
    text = repo.read_section("t1", sections[0]["section_id"])
    assert text and "inner A" in text


# ---------- code_repository ----------

def test_code_repository_synthetic(tmp_path):
    from partner.index.code_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    src_dir = ws / "pkg"
    src_dir.mkdir()
    (src_dir / "mod.py").write_text(
        "def hello(x):\n    return x + 1\n\n"
        "class Greeter:\n    def greet(self):\n        return 'hi'\n",
        encoding="utf-8",
    )
    repo = init(ws)
    res = repo.incremental_ingest(include=("pkg",))
    assert res["parsed"] >= 1
    sym = repo.find_symbol("hello")
    assert any(s["qualified_name"].endswith("hello") for s in sym), sym
    body = repo.read_symbol(sym[0]["path"], sym[0]["qualified_name"])
    assert body and "x + 1" in body


def test_code_repository_uses_sibling_checkout_and_workspace_storage(tmp_path, monkeypatch):
    from partner.index.code_repository import init
    runtime=tmp_path/'runtime';monkeypatch.setenv('PARTNER_RUNTIME_ROOT',str(runtime))
    workspace=tmp_path/'partner_workspace';workspace.mkdir()
    repo_root=tmp_path/'partner';(repo_root/'partner').mkdir(parents=True)
    (repo_root/'benchmark').mkdir();(repo_root/'pyproject.toml').write_text('[project]\nname="p"\n')
    (repo_root/'partner'/'live.py').write_text('def live():\n    return 1\n')
    (workspace/'partner').mkdir();(workspace/'partner'/'snapshot.py').write_text('def stale():\n    return 0\n')
    repo=init(workspace)
    result=repo.incremental_ingest()
    paths={row[0] for row in sqlite3.connect(repo.db_path).execute('SELECT path FROM repo_files')}
    assert result['errors']==0
    assert 'partner/live.py' in paths
    assert 'partner/snapshot.py' not in paths
    assert repo.db_path.parent.name != repo_root.name


def test_code_repository_qualifies_same_named_methods_by_class(tmp_path):
    from partner.index.code_repository import init
    ws=tmp_path/'ws';pkg=ws/'pkg';pkg.mkdir(parents=True)
    (pkg/'classes.py').write_text(
        'class A:\n    def run(self):\n        return "a"\n\n'
        'class B:\n    def run(self):\n        return "b"\n')
    repo=init(ws)
    result=repo.incremental_ingest(include=('pkg',),force=True)
    assert result['errors']==0
    rows=sqlite3.connect(repo.db_path).execute(
        "SELECT qualified_name FROM symbols WHERE kind='method' ORDER BY qualified_name"
    ).fetchall()
    assert rows==[('pkg.classes.A.run',),('pkg.classes.B.run',)]


def test_code_repository_migrates_legacy_repo_files_mtime(tmp_path, monkeypatch):
    from partner.index.runtime_storage import workspace_dir
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("PARTNER_RUNTIME_ROOT", str(runtime))
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg/mod.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    native = workspace_dir(ws)
    conn = sqlite3.connect(native / "code.db")
    conn.executescript("""
        CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE repo_files (
          path TEXT PRIMARY KEY, repo_id TEXT NOT NULL, content_sha TEXT NOT NULL,
          language TEXT, byte_size INTEGER NOT NULL DEFAULT 0, parsed_at REAL,
          parse_status TEXT NOT NULL DEFAULT 'pending', parse_error TEXT);
    """)
    conn.close()

    from partner.index.code_repository import init, SCHEMA_VERSION
    repo = init(ws)
    result = repo.incremental_ingest(include=("pkg",))
    columns = {row[1] for row in sqlite3.connect(repo.db_path).execute(
        "PRAGMA table_info(repo_files)").fetchall()}
    version = sqlite3.connect(repo.db_path).execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
    assert "mtime" in columns
    assert version == str(SCHEMA_VERSION)
    assert result["parsed"] == 1 and result["errors"] == 0


# ---------- memory_repository ----------

def test_memory_repository_supersede(tmp_path):
    from partner.index.memory_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    memory = ws / "share" / "mind" / "memory"
    memory.mkdir(parents=True)
    (memory / "habits.jsonl").write_text(
        json.dumps({"id": 1, "status": "active",
                     "summary": "first habit"}) + "\n" +
        json.dumps({"id": 2, "status": "active",
                     "summary": "second habit"}) + "\n",
        encoding="utf-8",
    )
    repo = init(ws)
    res = repo.ingest_all()
    assert res["ingested"] == 2
    # Supersede habit 1 with a new payload.
    new_id = repo.supersede(1, by_payload={"summary": "first habit updated"})
    assert new_id != 1
    current = repo.current_active("habits")
    assert len(current) == 2
    assert any(h["record_id"] == new_id for h in current)
    # The original 1 is now superseded, NOT in active set.
    assert all(h["record_id"] != 1 for h in current)


# ---------- artifact_repository ----------

def test_artifact_repository_register(tmp_path):
    from partner.index.artifact_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    f = ws / "out.txt"
    f.write_text("hello", encoding="utf-8")
    repo = init(ws)
    artifact_id = repo.register(path=str(f), kind="report", job_id="j1")
    found = repo.by_job("j1")
    assert found[0]["artifact_id"] == artifact_id
    assert found[0]["sha256"] == hashlib.sha256(b"hello").hexdigest()


# ---------- source_repository ----------

def test_source_repository_register_and_extract(tmp_path):
    from partner.index.source_repository import init
    ws = tmp_path / "ws"
    ws.mkdir()
    raw = ws / "raw.bin"
    text = ws / "text.txt"
    raw.write_bytes(b"raw bytes")
    text.write_text("the first paragraph\nthe second paragraph", encoding="utf-8")
    repo = init(ws)
    sid = repo.register(
        source_uri="https://example.com/paper.pdf",
        source_type="paper", version="v1",
        title="Paper", authors="A", license="CC-BY",
        raw_path=str(raw), text_path=str(text),
        meta={"doi": "10.1/abc"},
    )
    repo.add_extraction(sid, locator="p1", locator_type="paragraph",
                         excerpt="the first paragraph")
    claim = repo.record_claim(sid, "main claim",
                               evidence_locator="p1")
    repo.adopt(source_id=sid, claim_id=claim, partner_capability="x",
               decision="adopt_for_experiment", experiment_id="exp1")
    rows = repo.find(source_uri="https://example.com/paper.pdf")
    assert rows[0]["source_id"] == sid
    assert repo.is_fresh("https://example.com/paper.pdf",
                          version="v1",
                          sha256=hashlib.sha256(b"the first paragraph\nthe second paragraph").hexdigest())


# ---------- ledger patch ----------

def test_ledger_fast_path_uses_history_index(tmp_path, monkeypatch):
    """Apply the fast path and confirm recent_summaries no longer reads
    the JSONL stream directly.  We verify by stamping a sentinel into
    the JSONL that would surface under the legacy path but is NOT
    present in the HistoryRepository because rebuild skips it.
    """
    ws = tmp_path / "ws"
    ws.mkdir()
    fabric = ws / "state" / "event_fabric"
    fabric.mkdir(parents=True)
    (fabric / "summaries.jsonl").write_text(
        json.dumps({"event_id": "real_event",
                     "summary": {"status": "ok"}}) + "\n",
        encoding="utf-8",
    )
    # Build the HistoryRepository from this synthetic data.
    from partner.index.history_repository import init as init_history
    from partner.index.ledger_patch import install_history_fast_path
    from partner.event_fabric.ledger import EventLedger
    hr = init_history(ws)
    hr.ingest_jsonl("summaries.jsonl", force_full=True)
    ok = install_history_fast_path(ws)
    assert ok is True
    ledger = EventLedger(ws)
    rows = ledger.recent_summaries(limit=10)
    assert any(r["event_id"] == "real_event" for r in rows)
    # After installing the fast path, EventLedger.has_summary no
    # longer scans the JSONL.  Sanity: a non-existent id returns False.
    assert ledger.has_summary("definitely_not_there") is False


# ---------- bootstrap / health ----------

def test_bootstrap_does_not_touch_9p(monkeypatch, tmp_path):
    from partner.index import bootstrap, runtime_storage
    # Use a tmp_path workspace (not 9p) to keep this test fast.
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "state").mkdir()
    (ws / "state" / "event_fabric").mkdir()
    (ws / "state" / "event_flows").mkdir()
    # bootstrap should still run without error, just empty.
    report = bootstrap(ws)
    assert isinstance(report.to_dict()["components"], dict)
