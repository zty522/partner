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
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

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


GITHUB_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
MAX_TARBALL_BYTES = 40_000_000
MAX_EXTRACTED_BYTES = 80_000_000
MAX_TARBALL_MEMBERS = 5000
FETCH_TIMEOUT = 30.0


class LearningNetworkError(LearningError):
    """The source could not be fetched or its archive is unsafe."""


def _http_get(url: str, *, timeout: float = FETCH_TIMEOUT,
              max_bytes: int = MAX_TARBALL_BYTES,
              accept: str = "") -> bytes:
    headers = {"User-Agent": "partner-active-learning/1.3"}
    token = str(os.environ.get("GITHUB_TOKEN") or "").strip()
    if "api.github.com" in url and token:
        headers["Authorization"] = f"Bearer {token}"
    if accept:
        headers["Accept"] = accept
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            data = response.read(max_bytes + 1)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
        raise LearningNetworkError(f"fetch failed for {url}: {exc}") from exc
    if len(data) > max_bytes:
        raise LearningNetworkError(f"source exceeds {max_bytes} bytes: {url}")
    return data


def _safe_extract(tarball: bytes, destination: Path) -> int:
    """Extract a gzipped tarball without path traversal/symlinks; return files."""

    total = 0
    extracted = 0
    try:
        archive = tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz")
    except tarfile.TarError as exc:
        raise LearningNetworkError(f"invalid tarball: {exc}") from exc
    with archive:
        for member in archive:
            if extracted >= MAX_TARBALL_MEMBERS:
                raise LearningNetworkError("archive has too many members")
            name = member.name
            if name.startswith("/") or ".." in Path(name).parts:
                raise LearningNetworkError(f"unsafe archive member: {name}")
            if member.issym() or member.islnk() or member.isdev():
                continue
            if member.isdir():
                (destination / name).mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            total += int(member.size or 0)
            if total > MAX_EXTRACTED_BYTES:
                raise LearningNetworkError("archive expands beyond safety limit")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                continue
            target.write_bytes(source.read())
            extracted += 1
    # GitHub tarballs put everything under <repo>-<sha>/; strip that root.
    roots = [child for child in destination.iterdir() if child.is_dir()]
    top_files = [child for child in destination.iterdir() if child.is_file()]
    if len(roots) == 1 and not top_files:
        return _flatten_single_root(destination, roots[0])
    return extracted


def _flatten_single_root(destination: Path, root: Path) -> int:
    for child in list(root.iterdir()):
        shutil.move(str(child), str(destination / child.name))
    root.rmdir()
    return len([path for path in destination.rglob("*") if path.is_file()])


def fetch_github_source(url: str, *, ref: str = "", timeout: float = FETCH_TIMEOUT,
                        download: Optional[Callable[..., bytes]] = None,
                        workdir: Optional[str | Path] = None) -> Dict[str, Any]:
    """Download a public GitHub repository tarball and resolve its commit.

    Returns ``{root, url, commit, tarball_sha256, files}``; the caller owns
    ``root`` (``cleanup`` removes it).  Network is optional at the type level:
    tests inject ``download(url, timeout=...) -> bytes``.
    """

    match = GITHUB_URL_RE.match(str(url or "").strip())
    if not match:
        raise LearningNetworkError("url must look like https://github.com/<owner>/<repo>")
    owner, repo = match.group(1), match.group(2)
    fetcher = download or _http_get
    commit = ""
    if fetcher is _http_get:
        try:
            payload = _http_get(
                f"https://api.github.com/repos/{owner}/{repo}/commits/{ref or 'HEAD'}",
                timeout=timeout, max_bytes=200_000,
                accept="application/vnd.github+json")
            data = json.loads(payload.decode("utf-8", errors="replace"))
            commit = str(data.get("sha") or "")
        except (LearningNetworkError, ValueError):
            commit = ""
    if not ref:
        ref = commit or "HEAD"
    tarball = fetcher(f"https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}",
                      timeout=timeout, max_bytes=MAX_TARBALL_BYTES)
    if not isinstance(tarball, (bytes, bytearray)):
        raise LearningNetworkError("download must return bytes")
    root = Path(tempfile.mkdtemp(prefix="partner-ext-src-"))
    try:
        files = _safe_extract(bytes(tarball), root)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    if workdir is not None:
        target = Path(workdir)
        target.mkdir(parents=True, exist_ok=True)
        for child in list(root.iterdir()):
            shutil.move(str(child), str(target / child.name))
        shutil.rmtree(root, ignore_errors=True)
        root = target
    return {"root": root, "url": url, "commit": commit,
            "tarball_sha256": hashlib.sha256(bytes(tarball)).hexdigest(),
            "files": files}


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

    def learn_from_url(self, url: str, *, ref: str = "", timeout: float = FETCH_TIMEOUT,
                       download: Optional[Callable[..., bytes]] = None) -> Dict[str, Any]:
        """Fetch a public GitHub repo over the network, then learn from it."""

        fetched = fetch_github_source(url, ref=ref, timeout=timeout, download=download)
        root = Path(fetched["root"])
        try:
            result = self.learn(LearningSource(local_path=root, url=url,
                                               commit=str(fetched.get("commit") or ""),
                                               kind="github"))
        finally:
            shutil.rmtree(root, ignore_errors=True)
        result["fetched"] = {"url": url, "commit": fetched.get("commit") or "",
                             "tarball_sha256": fetched.get("tarball_sha256") or "",
                             "network": True}
        index_path = self.workspace / "state" / "active_learning" / "index.json"
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = {}
        index.setdefault("sources", []).append(result["fetched"])
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
        return result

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
    parser.add_argument("--path", default="", help="local source directory (fixture or clone)")
    parser.add_argument("--fetch-url", default="", help="public GitHub repo URL to download")
    parser.add_argument("--ref", default="", help="branch/tag/sha for --fetch-url")
    parser.add_argument("--url", default="")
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
    if args.fetch_url:
        result = learner.learn_from_url(args.fetch_url, ref=args.ref or args.commit)
    else:
        if not args.path:
            raise SystemExit("--path or --fetch-url is required")
        result = learner.learn({"local_path": args.path, "url": args.url,
                                "commit": args.commit, "license": args.license})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


__all__ = ["ExternalLearner", "LICENSE_ALLOWLIST", "LearningError", "LearningNetworkError",
           "LearningSource", "detect_license", "fetch_github_source", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
