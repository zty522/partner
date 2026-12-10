"""Compaction seam for message/context histories (deterministic default)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Protocol, runtime_checkable


@runtime_checkable
class Compactor(Protocol):
    def compact(self, messages: Iterable[Dict[str, Any]], *, max_chars: int) -> List[Dict[str, Any]]: ...


@dataclass
class DeterministicCompactor:
    keep_last: int = 4
    per_message_chars: int = 1200

    def compact(self, messages: Iterable[Dict[str, Any]], *, max_chars: int) -> List[Dict[str, Any]]:
        rows = [dict(row) for row in messages or [] if isinstance(row, dict)]
        budget = max(1, int(max_chars))
        selected = rows[-max(1, int(self.keep_last)):]
        out: List[Dict[str, Any]] = []
        used = 0
        for row in selected:
            text = str(row.get("content") or row.get("text") or "")
            clipped = text[: self.per_message_chars]
            cost = len(clipped) + 40
            if out and used + cost > budget:
                break
            item = dict(row)
            if len(text) > len(clipped):
                item["content"] = clipped + "\n...（compacted）"
            out.append(item)
            used += cost
        return out


def compact_messages(messages: Iterable[Dict[str, Any]], *, max_chars: int = 8000,
                     compactor: Compactor | None = None) -> List[Dict[str, Any]]:
    return (compactor or DeterministicCompactor()).compact(messages, max_chars=max_chars)


__all__ = ["Compactor", "DeterministicCompactor", "compact_messages"]
