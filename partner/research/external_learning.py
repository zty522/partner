"""Active Learning initial version (G13): external source -> knowledge candidates.

Scope and limits are deliberate:

* sources are GitHub-style repos or docs trees, consumed as **text** (README,
  docs, Python docstrings); untrusted code is never executed;
* license allowlist is checked before any extraction (unknown/copyleft rejected);
* security scan rejects path escapes/symlinks, binaries, oversized files and
  secret-looking content;
* evidence keeps url / commit / license / manifest sha256 / file hashes;
* learning only writes candidate JSON under the workspace; the public knowledge
  docs are written **only** by an explicit ``promote_candidate`` call through
  the ``RSIKnowledgeStore`` gate (human/benchmark approved).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

LICENSE_ALLOWLIST = {
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC",
    "MPL-2.0", "CC0-1.0", "CC-BY-4.0", "Unlicense",
}
LICENSE_DENY_HINTS = ("GPL", "AGPL", "LGPL", "proprietary", "All rights reserved")
MAX_FILE_BYTES = 1_000_000
MAX_FILES = 80
MAX_CANDIDATES = 6
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".py", ".rst"}
SECRET_RES = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*\S{6,}"),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
]


class LearningError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@dataclass
class LearningSource:
    local_path: Path
    url: str
    commit: str = ""
    license: str = ""
    kind: str = "github"


@dataclass
class LearningEvidence:
    url: str
    commit: str
    license: str
    manifest_sha256: str
    files: List[Dict[str, str]] = field(default_factory=list)
    fetched_at: str = field(default_factory=_now)

    def as_dict(self) -> Dict[str, Any]:
        return {"url": self.url, "commit": self.commit, "license": self.license,
                "manifest_sha256": self.manifest_sha256,
                "files": list(self.files), "fetched_at": self.fetched_at}


def detect_license(root: Path) -> tuple[str, str]:
    """Return (spdx_or_empty, reason). Only local fixtures/files are read."""

    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "COPYING.md"):
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")[:20000]
        lowered = text.lower()
        if "gnu affero" in lowered or "agpl" in lowered:
            return "", "AGPL is not allowed for external code learning"
        if "gnu general public" in lowered or "gpl" in lowered:
            return "", "GPL is not allowed for external code learning"
        if "mit license" in lowered or "permission is hereby granted, free of charge" in lowered:
            return "MIT", ""
        if "apache license" in lowered and "version 2.0" in lowered:
            return "Apache-2.0", ""
        if "redistribution and use in source and binary forms" in lowered:
            return ("BSD-3-Clause" if "neither the name" in lowered else "BSD-2-Clause"), ""
        if "isc license" in lowered or "permission to use, copy, modify, and/or distribute" in lowered:
            return "ISC", ""
        if "mozilla public license" in lowered:
            return "MPL-2.0", ""
        if "creative commons" in lowered and ("attribution 4.0" in lowered or "cc by 4.0" in lowered):
            return "CC-BY-4.0", ""
        return "", f"unrecognized license text in {name}"
    return "", "no license file"


def _read_text_files(root: Path) -> tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    files: List[Dict[str, Any]] = []
    rejected: List[Dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if len(files) >= MAX_FILES:
            break
        rel = path.relative_to(root).as_posix()
        if any(part in {".git", "__pycache__", "node_modules"} for part in path.parts):
            continue
        if path.is_symlink():
            try:
                path.resolve().relative_to(root.resolve())
            except ValueError:
                rejected.append({"path": rel, "reason": "symlink escapes source root"})
                continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            rejected.append({"path": rel, "reason": "non-text file not learned"})
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            rejected.append({"path": rel, "reason": f"read failed: {exc}"})
            continue
        if len(raw) > MAX_FILE_BYTES:
            rejected.append({"path": rel, "reason": "file too large"})
            continue
        if b"\x00" in raw:
            rejected.append({"path": rel, "reason": "binary content"})
            continue
        text = raw.decode("utf-8", errors="replace")
        for pattern in SECRET_RES:
            if pattern.search(text):
                rejected.append({"path": rel, "reason": "secret-like content rejected"})
                break
        else:
            files.append({"path": rel, "text": text, "sha256": _sha256_bytes(raw),
                          "chars": len(text)})
    for row in files:
        row.pop("text", None)
    return files, rejected


def _extract_candidates(source: LearningSource, files: List[Dict[str, Any]],
                        evidence: LearningEvidence) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    repo_name = source.url.rstrip("/").split("/")[-1] or source.local_path.name
    seen: set[str] = set()
    for row in files:
        path = source.local_path / row["path"]
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        blocks = re.split(r"\n\s*\n", text)
        picked = []
        for block in blocks:
            body = re.sub(r"^#+\s*", "", block.strip())
            if len(body) < 60:
                continue
            lowered = body.lower()
            if any(cue in lowered for cue in ("pattern", "contract", "should", "must",
                                              "做法", "机制", "接口", "通过", "原则", "模式")):
                picked.append(body)
            if len(picked) >= 2:
                break
        for block in picked:
            key = block[:60]
            if key in seen:
                continue
            seen.add(key)
            slug = re.sub(r"[^a-z0-9]+", "_", (repo_name + "_" + row["path"]).lower()).strip("_")[:40]
            knowledge_id = f"kn_ext_{slug or 'source'}_{len(candidates)+1}"
            candidates.append({
                "candidate_id": knowledge_id,
                "status": "candidate",
                "kind": "knowledge",
                "production_effect": False,
                "knowledge": {
                    "id": knowledge_id,
                    "title": f"外部学习：{repo_name} — {Path(row['path']).stem}"[:120],
                    "content": block[:1800],
                    "tags": ["rsi", "active-learning", source.kind],
                    "source": f"{source.url}@{source.commit or 'unknown'}#{row['path']}",
                    "evaluation": (f"license={evidence.license}; manifest_sha256="
                                   f"{evidence.manifest_sha256}; file_sha256={row['sha256']}"),
                    "version": 1,
                },
                "evidence": {**evidence.as_dict(), "extracted_from": row["path"]},
            })
            if len(candidates) >= MAX_CANDIDATES:
                return candidates
    return candidates


class ExternalLearner:
    def __init__(self, workspace: str | Path, *, repo_root: str | Path | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.repo_root = Path(repo_root).resolve() if repo_root else None

    def learn(self, source: LearningSource | Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(source, dict):
            source = LearningSource(local_path=Path(str(source.get("local_path") or "")),
                                    url=str(source.get("url") or ""),
                                    commit=str(source.get("commit") or ""),
                                    license=str(source.get("license") or ""),
                                    kind=str(source.get("kind") or "github"))
        root = source.local_path.expanduser().resolve()
        if not root.is_dir():
            raise LearningError(f"source path is not a directory: {root}")
        if not source.url.startswith(("https://github.com/", "https://", "docs://")):
            raise LearningError("source url must be https://github.com/... or https://...")
        detected, reason = detect_license(root)
        if not detected:
            raise LearningError(f"license rejected: {reason}")
        if detected not in LICENSE_ALLOWLIST:
            raise LearningError(f"license not allowed: {detected}")
        if source.license and source.license != detected:
            raise LearningError(f"declared license {source.license} != detected {detected}")
        files, rejected = _read_text_files(root)
        if not files:
            raise LearningError("no learnable text files (license/security gate rejected everything)")
        manifest = hashlib.sha256(
            "\n".join(f"{row['path']}:{row['sha256']}" for row in files).encode("utf-8")
        ).hexdigest()
        evidence = LearningEvidence(url=source.url, commit=source.commit,
                                    license=detected, manifest_sha256=manifest,
                                    files=[{"path": row["path"], "sha256": row["sha256"],
                                            "chars": row["chars"]} for row in files])
        candidates = _extract_candidates(source, files, evidence)
        if not candidates:
            raise LearningError("no reusable candidate extracted from source")
        candidate_dir = self.workspace / "state" / "active_learning" / "candidates"
        candidate_dir.mkdir(parents=True, exist_ok=True)
        for candidate in candidates:
            (candidate_dir / f"{candidate['candidate_id']}.json").write_text(
                json.dumps(candidate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        index_path = self.workspace / "state" / "active_learning" / "index.json"
        index = {"schema_version": 1, "updated_at": _now(),
                 "sources": [evidence.as_dict()],
                 "candidates": [row["candidate_id"] for row in candidates]}
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "evidence": evidence.as_dict(), "files": len(files),
                "rejected": rejected[:20], "candidates": candidates,
                "candidate_ids": [row["candidate_id"] for row in candidates],
                "production_effect": False, "requires_approval": True}

    def load_candidate(self, candidate_id: str) -> Dict[str, Any]:
        path = (self.workspace / "state" / "active_learning" / "candidates"
                / f"{candidate_id}.json")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LearningError(f"candidate not found: {candidate_id}") from exc
        return value if isinstance(value, dict) else {}

    def promote_candidate(self, candidate_id: str, *, approved: bool = False,
                          repo_root: str | Path | None = None) -> Dict[str, Any]:
        if not approved:
            raise LearningError("knowledge candidates require explicit approval before publishing")
        candidate = self.load_candidate(candidate_id)
        knowledge = candidate.get("knowledge") if isinstance(candidate.get("knowledge"), dict) else {}
        if not knowledge:
            raise LearningError("candidate has no knowledge payload")
        from partner.knowledge.rsi_knowledge import RSIKnowledgeStore

        store = RSIKnowledgeStore(repo_root or self.repo_root)
        published = store.publish(knowledge, workspace=str(self.workspace))
        candidate_path = (self.workspace / "state" / "active_learning" / "candidates"
                          / f"{candidate_id}.json")
        candidate["status"] = "published"
        candidate["published_path"] = published.get("path", "")
        candidate_path.write_text(json.dumps(candidate, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
        return {"ok": True, "published": published, "candidate": candidate}


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Active Learning external source learner")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--repo-root", default="")
    parser.add_argument("--path", required=True, help="local source directory (fixture or clone)")
    parser.add_argument("--url", required=True)
    parser.add_argument("--commit", default="")
    parser.add_argument("--license", default="")
    parser.add_argument("--promote", default="")
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args(argv)
    learner = ExternalLearner(args.workspace, repo_root=args.repo_root or None)
    if args.promote:
        print(json.dumps(learner.promote_candidate(args.promote, approved=args.approve),
                         ensure_ascii=False, indent=2))
        return 0
    result = learner.learn({"local_path": args.path, "url": args.url,
                            "commit": args.commit, "license": args.license})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


__all__ = ["ExternalLearner", "LICENSE_ALLOWLIST", "LearningError", "LearningSource",
           "detect_license", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
