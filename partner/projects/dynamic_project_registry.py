"""Dynamic project registry with optional semantic retrieval.

The existing :mod:`partner.projects.project_registry` already supports
``register_project`` / ``release_project`` / ``keep_project_private``
over a JSON file.  This module adds:

1. ``list_projects()`` — snapshot of all known projects (active + archived)
2. ``get_brief_summary(project_id)`` — first non-empty line of the brief
3. ``semantic_retrieve(text, top_k=3)`` — placeholder L3 of the
   classifier; returns ``[]`` when ``backend='none'``.

ADR 0099 §3 (L3 source for project_classifier).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True)
class ProjectRecord:
    project_id: str
    status: str  # "active" | "waiting" | "archived" | "private"
    owner_instance: str
    summary: str  # first 360 chars of project_brief.md or registry summary
    released_at: str = ""


@dataclass
class DynamicProjectRegistry:
    """Wraps partner.projects.project_registry for read-heavy L3 access."""

    workspace_root: Path
    backend: str = "none"  # "none" | "tfidf" | "embedding"
    _root: Path = field(init=False, repr=False)
    _registry_path: Path = field(init=False, repr=False)

    def __post_init__(self) -> None:
        root = Path(self.workspace_root).expanduser().resolve()
        if root.parent.name == "instances":
            root = root.parent.parent
        self._root = root
        # The existing registry lives under share/projects/registry.json
        self._registry_path = root / "share" / "projects" / "registry.json"

    # ----------------------------------------------------------------- read

    def _load_registry(self) -> dict:
        if not self._registry_path.exists():
            return {"projects": {}, "updated_at": ""}
        try:
            return json.loads(self._registry_path.read_text(encoding="utf-8",
                                                            errors="replace"))
        except (OSError, ValueError):
            return {"projects": {}, "updated_at": ""}

    def list_projects(self, *, include_archived: bool = False) -> list[ProjectRecord]:
        """Return all known projects.  Archived ones excluded by default."""
        data = self._load_registry()
        out: list[ProjectRecord] = []
        for key, row in data.get("projects", {}).items():
            status = str(row.get("status") or "waiting")
            if not include_archived and status == "archived":
                continue
            out.append(ProjectRecord(
                project_id=key,
                status=status,
                owner_instance=str(row.get("owner_instance") or ""),
                summary=str(row.get("summary") or "")[:360],
                released_at=str(row.get("released_at") or ""),
            ))
        # Sort: active first, then by project_id
        out.sort(key=lambda r: (0 if r.status == "active" else 1, r.project_id))
        return out

    def get_brief_summary(self, project_id: str) -> str:
        """Read the first meaningful paragraph of share/projects/<id>/project_brief.md."""
        path = self._root / "share" / "projects" / project_id / "project_brief.md"
        if not path.exists():
            return ""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        # First non-heading non-empty line
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            return re.sub(r"\s+", " ", stripped)[:360]
        return ""

    def semantic_retrieve(self, text: str, *, top_k: int = 3) -> list[ProjectRecord]:
        """L3 semantic search.  backend='none' returns []; tfidf is a stub."""
        if not text or not text.strip():
            return []
        if self.backend == "none":
            return []
        if self.backend == "tfidf":
            return self._tfidf_retrieve(text, top_k=top_k)
        if self.backend == "embedding":
            return self._embedding_retrieve(text, top_k=top_k)
        return []

    # -------------------------------------------------------- backend stubs

    def _tfidf_retrieve(self, text: str, *, top_k: int) -> list[ProjectRecord]:
        """Lightweight TF-IDF over brief summaries.

        Pure-python; no sklearn dependency.  Score = sum of token overlap
        with the brief summary, normalised by token count of the query.
        Stops early once we have ``top_k`` non-zero scores.
        """
        query_tokens = self._tokenize(text)
        if not query_tokens:
            return []
        scored: list[tuple[float, ProjectRecord]] = []
        for rec in self.list_projects(include_archived=False):
            if not rec.summary:
                continue
            brief_tokens = self._tokenize(rec.summary)
            if not brief_tokens:
                continue
            overlap = sum(1 for t in query_tokens if t in brief_tokens)
            if overlap == 0:
                continue
            score = overlap / max(1, len(query_tokens))
            scored.append((score, rec))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [rec for _, rec in scored[:top_k]]

    def _embedding_retrieve(self, text: str, *, top_k: int) -> list[ProjectRecord]:
        """Placeholder; left for a later ADR (0100) when embedding backend is
        chosen (sentence-transformers vs API call vs cached fingerprint)."""
        return []

    # ----------------------------------------------------------- helpers

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        """Split text into tokens.

        For CJK runs, emit each character as its own token so partial-word
        overlap (e.g. "蛋白质" vs "蛋白") is detected.  For ASCII, emit
        whole words (lowercased).  This is intentionally simple — Phase 2
        does not need true word segmentation.
        """
        out: list[str] = []
        for run in re.findall(r"[\w\u4e00-\u9fff-]+|[^\w\u4e00-\u9fff-]+", text.lower()):
            if not run:
                continue
            # CJK runs: split per character
            if re.search(r"[\u4e00-\u9fff]", run):
                out.extend(ch for ch in run if not ch.isspace())
            else:
                # ASCII run: keep whole words
                stripped = run.strip()
                if stripped:
                    out.append(stripped)
        return out


__all__ = ["DynamicProjectRegistry", "ProjectRecord"]
