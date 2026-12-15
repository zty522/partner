"""U5: optional BubbleView materialization migration (idempotent + backup + rollback)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "migrate_conversations_to_bubble_framework.py"


def _ws(tmp_path):
    ws = tmp_path / "ws"
    (ws / "conversations").mkdir(parents=True)
    conversation = {
        "conversation_id": "conv_aaaaaaaaaaaa", "title": "迁移测试",
        "created_at": "2026-12-15T00:00:00+00:00", "updated_at": "2026-12-15T00:00:00+00:00",
        "messages": [
            {"message_id": "m1", "role": "user", "text": "原文一", "ts": "t1", "status": "done"},
            {"message_id": "m2", "role": "assistant", "text": "原文二", "ts": "t2", "status": "done",
             "extra": {"kind": "work", "job_id": "job_gone", "steps": [
                 {"ts": "t", "label": "步骤", "detail": "d", "status": "ok"}]}},
            {"message_id": "m3", "role": "assistant", "text": "原文三", "ts": "t3", "status": "done",
             "extra": {"kind": "chat"}},
        ],
    }
    (ws / "conversations" / "conv_aaaaaaaaaaaa.json").write_text(
        json.dumps(conversation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ws, conversation


def _run(ws, *args):
    proc = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(ws), *args],
                          capture_output=True, text=True, timeout=60)
    return proc


def _json(proc):
    return json.loads(proc.stdout)


def test_dry_run_does_not_write(tmp_path):
    ws, original = _ws(tmp_path)
    before = (ws / "conversations" / "conv_aaaaaaaaaaaa.json").read_bytes()
    proc = _run(ws, "--dry-run", "--json")
    assert proc.returncode == 0, proc.stderr
    stats = _json(proc)
    assert stats["mode"] == "dry-run"
    assert stats["conversations"] == 1 and stats["messages"] == 3
    assert stats["would_update"] == 3 and stats["updated"] == 0
    assert stats["missing_jobs"] == 1 and stats["failed"] == 0
    assert before == (ws / "conversations" / "conv_aaaaaaaaaaaa.json").read_bytes()
    assert not list(ws.glob("conversations.bak-*"))
    assert json.loads(before) == original


def test_apply_backup_idempotent_and_text_preserved(tmp_path):
    ws, original = _ws(tmp_path)
    original_bytes = (ws / "conversations" / "conv_aaaaaaaaaaaa.json").read_bytes()
    first = _run(ws, "--apply", "--json")
    assert first.returncode == 0, first.stderr
    stats = _json(first)
    assert stats["updated"] == 1 and stats["would_update"] == 3 and stats["failed"] == 0
    backup = Path(stats["backup"])
    assert backup.is_dir()
    assert (backup / "conv_aaaaaaaaaaaa.json").read_bytes() == original_bytes
    migrated = json.loads((ws / "conversations" / "conv_aaaaaaaaaaaa.json").read_text())
    assert migrated["messages"][0]["text"] == "原文一"
    assert migrated["messages"][1]["text"] == "原文二"
    for message in migrated["messages"]:
        assert message["bubble_schema_version"] == 1
        assert isinstance(message["bubble"], dict)
        assert message["bubble"]["schema_version"] == 1
        assert message["bubble_sha256"]
    assert migrated["messages"][1]["bubble"]["flow_type"] == "iteration"
    assert migrated["messages"][1]["bubble"]["extra"]["job_missing"] is True
    assert migrated["messages"][2]["bubble"]["flow_type"] == "direct"
    # extra is untouched (only new message-level keys were added)
    assert migrated["messages"][1]["extra"] == original["messages"][1]["extra"]

    second = _run(ws, "--apply", "--json")
    assert second.returncode == 0, second.stderr
    stats2 = _json(second)
    assert stats2["would_update"] == 0 and stats2["updated"] == 0
    assert stats2["already_current"] == 3 and stats2["backup"] == ""
    assert len(list(ws.glob("conversations.bak-*"))) == 1

    verify = _run(ws, "--verify", "--json")
    assert verify.returncode == 0, verify.stderr
    assert _json(verify)["ok"] is True


def test_verify_detects_stale_materialization(tmp_path):
    ws, _ = _ws(tmp_path)
    assert _run(ws, "--apply", "--json").returncode == 0
    path = ws / "conversations" / "conv_aaaaaaaaaaaa.json"
    data = json.loads(path.read_text())
    data["messages"][0]["bubble"]["final_text"] = "篡改的缓存"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    verify = _run(ws, "--verify", "--json")
    assert verify.returncode == 1
    stats = _json(verify)
    assert stats["ok"] is False and stats["would_update"] == 1


def test_rollback_restores_backup_bytes(tmp_path):
    ws, _ = _ws(tmp_path)
    path = ws / "conversations" / "conv_aaaaaaaaaaaa.json"
    original = path.read_bytes()
    stats = _json(_run(ws, "--apply", "--json"))
    assert path.read_bytes() != original
    restored = _run(ws, "--rollback", stats["backup"], "--json")
    assert restored.returncode == 0, restored.stderr
    data = _json(restored)
    assert data["mode"] == "rollback" and data["restored"] == 1
    assert path.read_bytes() == original
    assert "bubble_sha256" not in path.read_text()


def test_rollback_missing_dir_fails(tmp_path):
    ws, _ = _ws(tmp_path)
    proc = _run(ws, "--rollback", ws / "does-not-exist")
    assert proc.returncode != 0
