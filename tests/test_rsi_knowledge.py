"""G8: governed RSI knowledge publish/search + context-selector integration."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.events.research import knowledge as knowledge_events
from partner.governance import context_selector
from partner.knowledge.rsi_knowledge import (KnowledgeError, RSIKnowledgeStore,
                                             new_knowledge_id)


def _candidate(**overrides):
    value = {
        "id": "kn_demo_memory",
        "title": "RSI 知识：门禁发布与检索",
        "content": "知识条目必须带来源与验证方式，并只通过 knowledge.publish 写入。",
        "tags": ["rsi", "knowledge", "governance"],
        "source": "docs/rsi/interfaces/composition.md",
        "evaluation": "tests/test_rsi_knowledge.py",
        "version": 1,
    }
    value.update(overrides)
    return value


def test_publish_write_index_and_search(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs/rsi/knowledge").mkdir(parents=True)
    workspace = tmp_path / "ws"
    store = RSIKnowledgeStore(repo)
    result = store.publish(_candidate(), workspace=str(workspace))
    assert result["ok"] is True and result["status"] == "published"
    md = repo / "docs/rsi/knowledge/kn_demo_memory.md"
    assert md.is_file() and "source:" in md.read_text(encoding="utf-8")
    index = json.loads((repo / "docs/rsi/knowledge/index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in index["entries"]] == ["kn_demo_memory"]
    hits = store.search("governance")
    assert hits and hits[0]["id"] == "kn_demo_memory"
    documents = store.documents()
    assert documents[0]["id"] == "knowledge_kn_demo_memory"
    assert documents[0]["path"].endswith("kn_demo_memory.md")
    log = (workspace / "state/knowledge/publish_log.jsonl").read_text(encoding="utf-8")
    assert "kn_demo_memory" in log


def test_publish_rejects_invalid_conflicting_and_unsafe_entries(tmp_path):
    store = RSIKnowledgeStore(tmp_path)
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(id="Bad ID"))
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(source=""))
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(evaluation=""))
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(tags=[]))
    secret_path = "/export/" + "home/someone/private/notes.md"
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(source=secret_path))
    store.publish(_candidate())
    # same version, changed content -> bump required
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(content="完全不同的内容，需要新版本号才能覆盖旧知识。"))
    # older version rejected
    with pytest.raises(KnowledgeError):
        store.publish(_candidate(version=0))
    # identical publish is idempotent
    again = store.publish(_candidate())
    assert again["status"] == "unchanged"
    bumped = store.publish(_candidate(version=2, content="新版内容：知识更新必须显式提升版本号，否则门禁拒绝覆盖旧知识。"))
    assert bumped["entry"]["version"] == 2


def test_knowledge_publish_event_and_search(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs/rsi/knowledge").mkdir(parents=True)
    ctx = SimpleNamespace(workspace=str(tmp_path / "ws"))
    value = knowledge_events.knowledge_publish(ctx, {
        "repo_root": str(repo),
        "knowledge_candidate": _candidate(),
    })
    assert value["ok"] is True
    assert (repo / "docs/rsi/knowledge/kn_demo_memory.md").is_file()
    missing = knowledge_events.knowledge_publish(ctx, {"repo_root": str(repo)})
    assert missing["ok"] is False
    found = knowledge_events.knowledge_search(ctx, {"repo_root": str(repo), "query": "governance"})
    assert found["semantic_output"]["count"] == 1


def test_context_selector_merges_knowledge_documents(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "rsi.md"
    doc.write_text("---\nid: rsi\n---\n# RSI\n契约文档。\n", encoding="utf-8")
    catalog = docs / "catalog.yaml"
    catalog.write_text(json.dumps({"documents": [{
        "id": "rsi_doc", "path": "docs/rsi.md", "title": "RSI 文档",
        "tier": "L2", "authority": "canonical", "tags": ["rsi"],
        "max_chars": 2000,
    }]}), encoding="utf-8")
    known = docs / "rsi" / "knowledge"
    known.mkdir(parents=True)
    store = RSIKnowledgeStore(tmp_path)
    store.publish(_candidate(tags=["rsi", "knowledge", "fast-flow"]))
    monkeypatch.setenv("PARTNER_REPO_ROOT", str(tmp_path))
    monkeypatch.setattr(context_selector, "REPO_ROOT", tmp_path)
    selection, bundle = context_selector.select_context(
        str(tmp_path / "ws"), "rsi knowledge fast-flow", budget_chars=4000,
        catalog_path=catalog)
    ids = [row["document_id"] for row in selection.selected]
    assert "knowledge_kn_demo_memory" in ids
    assert "knowledge_kn_demo_memory" in bundle


def test_event_catalog_contains_knowledge_events():
    from partner.events import builtin_definitions

    names = {definition.name for definition in builtin_definitions()}
    assert {"research.knowledge_publish", "research.knowledge_search"} <= names


def test_new_knowledge_id_is_valid():
    value = new_knowledge_id()
    assert value.startswith("kn_") and len(value) > 4


def test_archive_deletes_entry_and_keeps_tombstone(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs/rsi/knowledge").mkdir(parents=True)
    workspace = tmp_path / "ws"
    store = RSIKnowledgeStore(repo)
    store.publish(_candidate(), workspace=str(workspace))
    assert (repo / "docs/rsi/knowledge/kn_demo_memory.md").is_file()
    value = store.archive("kn_demo_memory", reason="superseded by newer contract",
                          workspace=str(workspace))
    assert value["ok"] is True and value["status"] == "archived"
    assert not (repo / "docs/rsi/knowledge/kn_demo_memory.md").exists()
    index = json.loads((repo / "docs/rsi/knowledge/index.json").read_text())
    assert index["entries"] == []
    archive = json.loads((repo / "docs/rsi/knowledge/archive.json").read_text())
    assert archive["entries"][0]["id"] == "kn_demo_memory"
    assert archive["entries"][0]["version"] == 1
    assert "content" not in archive["entries"][0]
    assert store.search("governance") == []
    assert store.documents() == []
    log = (workspace / "state/knowledge/publish_log.jsonl").read_text(encoding="utf-8")
    assert '"event": "archive"' in log
    with pytest.raises(KnowledgeError, match="already archived"):
        store.archive("kn_demo_memory", reason="again")
    with pytest.raises(KnowledgeError, match="not found"):
        store.archive("kn_missing", reason="no such entry")


def test_archived_entry_requires_newer_version_to_restore(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs/rsi/knowledge").mkdir(parents=True)
    store = RSIKnowledgeStore(repo)
    store.publish(_candidate())
    store.archive("kn_demo_memory", reason="retired for test")
    with pytest.raises(KnowledgeError, match="archived at v1"):
        store.publish(_candidate())
    with pytest.raises(KnowledgeError, match="archived at v1"):
        store.publish(_candidate(version=1, content="内容变了但版本没有提升，门禁仍然必须拒绝这次发布。"))
    restored = store.publish(_candidate(version=2, content="恢复后的新版本内容，必须显式提升版本号。"))
    assert restored["status"] == "published"
    assert store.get("kn_demo_memory")["version"] == 2
    tombstone = store.archived_entry("kn_demo_memory")
    assert tombstone["restored_version"] == 2
    assert (repo / "docs/rsi/knowledge/kn_demo_memory.md").is_file()


def test_knowledge_archive_event_requires_id_and_reason(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs/rsi/knowledge").mkdir(parents=True)
    store = RSIKnowledgeStore(repo)
    store.publish(_candidate())
    ctx = SimpleNamespace(workspace=str(tmp_path / "ws"))
    missing = knowledge_events.knowledge_archive(ctx, {"repo_root": str(repo)})
    assert missing["ok"] is False
    no_reason = knowledge_events.knowledge_archive(
        ctx, {"repo_root": str(repo), "knowledge_id": "kn_demo_memory"})
    assert no_reason["ok"] is False
    value = knowledge_events.knowledge_archive(
        ctx, {"repo_root": str(repo), "knowledge_id": "kn_demo_memory",
              "reason": "event archive test"})
    assert value["ok"] is True
    assert store.get("kn_demo_memory") is None
