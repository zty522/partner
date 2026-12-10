"""Bounded output spill: keep responses small, preserve full evidence on disk."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class SpillResult:
    text: str
    spilled: bool
    path: str
    sha256: str
    original_chars: int
    clipped_chars: int

    def as_dict(self) -> dict:
        return {"text": self.text, "spilled": self.spilled, "path": self.path,
                "sha256": self.sha256, "original_chars": self.original_chars,
                "clipped_chars": self.clipped_chars}


def bound_output(text: str, *, max_chars: int, spill_dir: str | Path,
                 name: str = "output") -> SpillResult:
    raw = str(text or "")
    if len(raw) <= max(0, int(max_chars)):
        return SpillResult(raw, False, "", hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                           len(raw), len(raw))
    directory = Path(spill_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "._-")[:60] or "output"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    path = directory / f"{safe}_{digest[:12]}.txt"
    path.write_text(raw, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    limit = max(0, int(max_chars))
    head = raw[: max(1, limit - 80)]
    tail_note = f"\n...（已截断；完整 {len(raw)} 字，sha256={digest[:16]}，spill={path.name}）"
    clipped = (head + tail_note)[:max(limit, 1)]
    return SpillResult(clipped, True, str(path), digest, len(raw), len(clipped))


__all__ = ["SpillResult", "bound_output"]
