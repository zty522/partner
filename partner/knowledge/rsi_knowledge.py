"""RSI knowledge memory: governed publish + search for ``docs/rsi/knowledge``.

This is the only writer for the public RSI knowledge directory.  Entries are
Markdown files with YAML front matter; ``index.json`` is the machine index used
by the context selector.  Publishing is a gate, not a dump: entries need a
source, an evaluation method, valid tags and monotonic versions; secrets/private
paths are rejected.  A local append-only publish log (workspace state) records
who/when/what for audit.
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,63}$")
SECRET_RES = [
    re.compile(r"/export/" + "home/"),
    re.compile(r"/home/[A-Za-z0-9_.-]+/"),
    re.compile(r"(?i)api[_-]?key\s*[:=]\s*\S"),
    re.compile(r"(?i)password\s*[:=]\s*\S"),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
]
KNOWLEDGE_REL = Path("docs") / "rsi" / "knowledge"
MAX_CONTENT = 20000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def repo_root_from_workspace(workspace: str | None = None) -> Path:
    override = str(os.environ.get("PARTNER_REPO_ROOT") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    import partner

    return Path(partner.__file__).resolve().parents[1]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class KnowledgeError(ValueError):
    """Candidate knowledge is malformed, unsafe or conflicts with the index."""


class RSIKnowledgeStore:
    def __init__(self, repo_root: str | Path | None = None) -> None:
        self.repo_root = Path(repo_root).expanduser().resolve() if repo_root else repo_root_from_workspace()
        self.directory = self.repo_root / KNOWLEDGE_REL
        self.index_path = self.directory / "index.json"
        self.archive_path = self.directory / "archive.json"

    # ── read ──────────────────────────────────────────────────────────
    def index(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"schema_version": 1, "updated_at": "", "entries": []}
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            return {"schema_version": 1, "updated_at": "", "entries": []}
        return data

    def entries(self) -> List[Dict[str, Any]]:
        return [dict(row) for row in self.index().get("entries") or [] if isinstance(row, dict)]

    def get(self, knowledge_id: str) -> Optional[Dict[str, Any]]:
        for row in self.entries():
            if str(row.get("id")) == str(knowledge_id):
                return row
        return None

    def archived(self) -> List[Dict[str, Any]]:
        """Tombstones of archived knowledge entries (metadata only, no content)."""

        try:
            data = json.loads(self.archive_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("entries") if isinstance(data, dict) else None
        return [dict(row) for row in rows or [] if isinstance(row, dict)]

    def archived_entry(self, knowledge_id: str) -> Optional[Dict[str, Any]]:
        for row in self.archived():
            if str(row.get("id")) == str(knowledge_id):
                return row
        return None

    def _save_archive(self, rows: List[Dict[str, Any]]) -> None:
        payload = {"schema_version": 1, "updated_at": _now(),
                   "entries": sorted(rows, key=lambda row: str(row.get("id")))}
        _atomic_write(self.archive_path,
                      json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    def documents(self) -> List[Dict[str, Any]]:
        """Catalog-style rows for the context selector (documents to load)."""

        rows: List[Dict[str, Any]] = []
        for entry in self.entries():
            path = self.directory / f"{entry['id']}.md"
            if not path.is_file():
                continue
            rows.append({
                "id": f"knowledge_{entry['id']}",
                "path": str(path.relative_to(self.repo_root)),
                "title": str(entry.get("title") or entry["id"]),
                "tier": "L2",
                "authority": "current",
                "tags": (["rsi", "knowledge"] + [str(tag) for tag in entry.get("tags") or []]),
                "updated_at": str(entry.get("updated_at") or ""),
                "owner": "partner",
                "max_chars": 12000,
                "source": str(entry.get("source") or ""),
            })
        return rows

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        needle = str(query or "").strip().lower()
        hits: List[Dict[str, Any]] = []
        for entry in self.entries():
            haystack = " ".join([str(entry.get("id")), str(entry.get("title")),
                                 " ".join(str(tag) for tag in entry.get("tags") or [])]).lower()
            path = self.directory / f"{entry['id']}.md"
            content = ""
            try:
                text = path.read_text(encoding="utf-8")
                content = text.split("---\n", 2)[-1][:MAX_CONTENT]
            except OSError:
                pass
            score = 0
            if needle and needle in haystack:
                score += 3
            if needle and needle in content.lower():
                score += 1
            if score:
                hits.append({**entry, "score": score,
                             "snippet": content.strip()[:300]})
        hits.sort(key=lambda row: (-int(row["score"]), str(row["id"])))
        return hits[: max(1, int(limit))]

    # ── publish ───────────────────────────────────────────────────────
    @staticmethod
    def validate(candidate: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(candidate, dict):
            raise KnowledgeError("knowledge candidate must be an object")
        knowledge_id = str(candidate.get("id") or "").strip()
        if not ID_RE.match(knowledge_id):
            raise KnowledgeError("id must match ^[a-z][a-z0-9_.-]{2,63}$")
        title = str(candidate.get("title") or "").strip()
        if not 4 <= len(title) <= 200:
            raise KnowledgeError("title must be 4-200 characters")
        content = str(candidate.get("content") or "").strip()
        if not 20 <= len(content) <= MAX_CONTENT:
            raise KnowledgeError(f"content must be 20-{MAX_CONTENT} characters")
        tags = [str(tag).strip() for tag in candidate.get("tags") or [] if str(tag).strip()]
        if not tags:
            raise KnowledgeError("at least one tag is required")
        source = str(candidate.get("source") or "").strip()
        if not source:
            raise KnowledgeError("source is required (url/docs ref/job/benchmark)")
        evaluation = str(candidate.get("evaluation") or "").strip()
        if not evaluation:
            raise KnowledgeError("evaluation is required (how it was verified)")
        blob = " ".join([title, content, source, evaluation])
        for pattern in SECRET_RES:
            if pattern.search(blob):
                raise KnowledgeError(f"candidate contains forbidden private pattern: {pattern.pattern}")
        raw_version = candidate.get("version", 1)
        try:
            version = 1 if raw_version in (None, "") else int(raw_version)
        except (TypeError, ValueError):
            raise KnowledgeError("version must be an integer")
        if version < 1:
            raise KnowledgeError("version must be >=1")
        return {"id": knowledge_id, "title": title, "content": content,
                "tags": tags, "source": source, "evaluation": evaluation,
                "version": version}

    def publish(self, candidate: Dict[str, Any], *,
                workspace: str | None = None) -> Dict[str, Any]:
        entry = self.validate(candidate)
        existing = self.get(entry["id"])
        tombstone = self.archived_entry(entry["id"])
        if existing is None and tombstone is not None:
            archived_version = int(tombstone.get("version") or 1)
            if entry["version"] <= archived_version:
                raise KnowledgeError(
                    f"entry is archived at v{archived_version}; publish a newer version to restore")
        if existing is not None:
            old_version = int(existing.get("version") or 1)
            if entry["version"] < old_version:
                raise KnowledgeError(
                    f"version {entry['version']} is older than existing {old_version}")
            if entry["version"] == old_version:
                # identical content is idempotent; changed content needs a bump
                old_path = self.directory / f"{entry['id']}.md"
                old_text = old_path.read_text(encoding="utf-8") if old_path.is_file() else ""
                if old_text == self._render(entry):
                    return {"ok": True, "status": "unchanged", "entry": existing}
                raise KnowledgeError("content changed; bump version for an update")
        rendered = self._render(entry)
        knowledge_path = self.directory / f"{entry['id']}.md"
        _atomic_write(knowledge_path, rendered)
        index = self.index()
        rows = [row for row in index.get("entries") or [] if row.get("id") != entry["id"]]
        rows.append({
            "id": entry["id"], "title": entry["title"], "tags": entry["tags"],
            "source": entry["source"], "evaluation": entry["evaluation"],
            "version": entry["version"], "updated_at": _now(),
            "path": knowledge_path.relative_to(self.repo_root).as_posix(),
        })
        rows.sort(key=lambda row: str(row.get("id")))
        index.update({"schema_version": 1, "updated_at": _now(), "entries": rows})
        _atomic_write(self.index_path, json.dumps(index, ensure_ascii=False, indent=2) + "\n")
        if tombstone is not None:
            # Restoring a previously archived id: keep the tombstone as history
            # and record which version restored it.
            rows = [row for row in self.archived() if str(row.get("id")) != entry["id"]]
            rows.append({**tombstone, "restored_at": _now(),
                         "restored_version": entry["version"]})
            self._save_archive(rows)
        self._log_publish(entry, workspace)
        return {"ok": True, "status": "published", "entry": entry,
                "path": knowledge_path.relative_to(self.repo_root).as_posix()}

    def archive(self, knowledge_id: str, *, reason: str,
                workspace: str | None = None) -> Dict[str, Any]:
        """Retire an active entry: delete its Markdown, drop it from the index and
        keep a metadata-only tombstone for audit/version monotonicity."""

        knowledge_id = str(knowledge_id or "").strip()
        reason = str(reason or "").strip()
        if len(reason) < 4:
            raise KnowledgeError("archive reason must be at least 4 characters")
        entry = self.get(knowledge_id)
        if entry is None:
            if self.archived_entry(knowledge_id) is not None:
                raise KnowledgeError(f"knowledge entry is already archived: {knowledge_id}")
            raise KnowledgeError(f"knowledge entry not found: {knowledge_id}")
        path = self.directory / f"{knowledge_id}.md"
        try:
            if path.is_file():
                path.unlink()
        except OSError as exc:
            raise KnowledgeError(f"cannot delete {path}: {exc}") from exc
        index = self.index()
        rows = [row for row in index.get("entries") or []
                if str(row.get("id")) != knowledge_id]
        index.update({"schema_version": 1, "updated_at": _now(), "entries": rows})
        _atomic_write(self.index_path, json.dumps(index, ensure_ascii=False, indent=2) + "\n")
        tombstone = {
            "id": knowledge_id,
            "title": str(entry.get("title") or ""),
            "version": int(entry.get("version") or 1),
            "source": str(entry.get("source") or ""),
            "evaluation": str(entry.get("evaluation") or ""),
            "archived_at": _now(),
            "reason": reason[:500],
        }
        self._save_archive([row for row in self.archived()
                            if str(row.get("id")) != knowledge_id] + [tombstone])
        self._log_archive(tombstone, workspace)
        return {"ok": True, "status": "archived", "entry": entry,
                "tombstone": tombstone, "path": ""}

    def _log_archive(self, tombstone: Dict[str, Any], workspace: str | None) -> None:
        if not workspace:
            return
        path = Path(workspace).expanduser() / "state" / "knowledge" / "publish_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": _now(), "event": "archive", "id": tombstone["id"],
               "version": tombstone["version"], "reason": tombstone["reason"]}
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    @staticmethod
    def _render(entry: Dict[str, Any]) -> str:
        tags = json.dumps(entry["tags"], ensure_ascii=False)
        front = (
            "---\n"
            f"id: {entry['id']}\n"
            f"title: {entry['title']}\n"
            f"tags: {tags}\n"
            f"source: {json.dumps(entry['source'], ensure_ascii=False)}\n"
            f"evaluation: {json.dumps(entry['evaluation'], ensure_ascii=False)}\n"
            f"version: {entry['version']}\n"
            f"updated_at: {_now()}\n"
            "---\n\n"
        )
        return front + f"# {entry['title']}\n\n{entry['content']}\n"

    def _log_publish(self, entry: Dict[str, Any], workspace: str | None) -> None:
        if not workspace:
            return
        path = Path(workspace).expanduser() / "state" / "knowledge" / "publish_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": _now(), "id": entry["id"], "version": entry["version"],
               "source": entry["source"], "evaluation": entry["evaluation"]}
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def new_knowledge_id(prefix: str = "kn") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="RSI knowledge store operations")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--repo-root", default="")
    parser.add_argument("--archive", default="", help="knowledge id to archive")
    parser.add_argument("--reason", default="", help="required archive reason")
    args = parser.parse_args(argv)
    store = RSIKnowledgeStore(args.repo_root or None)
    if args.archive:
        try:
            value = store.archive(args.archive, reason=args.reason,
                                 workspace=args.workspace or None)
        except KnowledgeError as exc:
            print(f"archive failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"entries": store.entries(), "archived": store.archived()},
                     ensure_ascii=False, indent=2))
    return 0


__all__ = ["KNOWLEDGE_REL", "KnowledgeError", "RSIKnowledgeStore",
           "new_knowledge_id", "repo_root_from_workspace", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
