"""Tests for partner.projects.session_context. ADR 0099 §3 L2 source."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import pytest

from partner.projects.session_context import SessionContext, SessionBinding


@pytest.fixture()
def tmp_workspace():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


def test_lookup_miss_returns_none(tmp_workspace):
    ctx = SessionContext(workspace_root=tmp_workspace)
    assert ctx.lookup("conv-unknown") is None


def test_bind_and_lookup_hit(tmp_workspace):
    ctx = SessionContext(workspace_root=tmp_workspace)
    ctx.bind("conv-1", "ompA_inhibitor")
    assert ctx.lookup("conv-1") == "ompA_inhibitor"


def test_multiple_binds_same_conversation_returns_freshest(tmp_workspace):
    ctx = SessionContext(workspace_root=tmp_workspace)
    ctx.bind("conv-1", "project_a")
    time.sleep(0.01)
    ctx.bind("conv-1", "project_b")
    assert ctx.lookup("conv-1") == "project_b"


def test_ttl_expiry_returns_none(tmp_workspace):
    """A binding older than ttl_seconds is invisible to lookup."""
    ctx = SessionContext(workspace_root=tmp_workspace, ttl_seconds=60)
    # Manually plant an old binding
    ctx.bind("conv-old", "stale_project")
    p = tmp_workspace / "state/application/session_context.jsonl"
    rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    # rewrite with ancient last_seen
    rows[0]["last_seen"] = time.time() - 9999
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    assert ctx.lookup("conv-old") is None


def test_evict_expired_removes_old_rows(tmp_workspace):
    ctx = SessionContext(workspace_root=tmp_workspace, ttl_seconds=60)
    ctx.bind("conv-A", "pA")
    ctx.bind("conv-B", "pB")
    # age out conv-A
    p = tmp_workspace / "state/application/session_context.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(l) for l in lines if l.strip()]
    for row in rows:
        if row["conversation_id"] == "conv-A":
            row["last_seen"] = time.time() - 9999
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    evicted = ctx.evict_expired()
    assert evicted == 1
    assert ctx.lookup("conv-A") is None
    assert ctx.lookup("conv-B") == "pB"


def test_bind_creates_storage_file(tmp_workspace):
    """bind() must create the JSONL file on first call."""
    ctx = SessionContext(workspace_root=tmp_workspace)
    ctx.bind("conv-x", "proj-x")
    assert (tmp_workspace / "state/application/session_context.jsonl").exists()


def test_workspace_can_be_instance_dir(tmp_workspace):
    """SessionContext should collapse .../instances/<id> to root."""
    inst = tmp_workspace / "instances" / "02"
    inst.mkdir(parents=True)
    ctx = SessionContext(workspace_root=inst)
    ctx.bind("conv-i", "pI")
    assert ctx.lookup("conv-i") == "pI"
    # Storage landed at root, not under instances/02
    assert (tmp_workspace / "state/application/session_context.jsonl").exists()


def test_empty_conversation_id_returns_none(tmp_workspace):
    ctx = SessionContext(workspace_root=tmp_workspace)
    ctx.bind("conv-real", "pR")
    assert ctx.lookup("") is None


def test_concurrent_binds_keep_history(tmp_workspace):
    """Append-only: even after many binds the file grows, but lookup always
    returns the freshest.  This protects against losing the history if
    something later wants to analyse binding-frequency."""
    ctx = SessionContext(workspace_root=tmp_workspace)
    for i in range(20):
        ctx.bind("conv-hot", f"project_{i}")
        time.sleep(0.001)
    assert ctx.lookup("conv-hot") == "project_19"
    # File has all 20 rows
    p = tmp_workspace / "state/application/session_context.jsonl"
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(rows) == 20
