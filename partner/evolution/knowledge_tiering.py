"""Knowledge tiering (B4, partner-native; complements mind_lab notes).

Knowledge is consumed at different trust levels.  A note/rule that has been
verified by real evidence multiple times is a fact; a single-pass observation is
pending validation; a model guess is an assumption.  Mixing tiers silently is
how unreliable knowledge degrades decisions.

Tiers:
  T1 已多次验证（verified_count>=2 且 status 确认）或 evidence 多条 + 高置信
  T2 已单次验证/证据确凿（verified_count>=1，置信 >=0.6）
  T3 待验证/单源（低置信或 status 待定）
  T4 假设/推断/无证据（置信 <0.4 或无来源）

Deterministic and LLM-free.
"""
from __future__ import annotations

from typing import Any

_CONFIRMED_STATUS = {"confirmed", "adopted", "fixed", "active", "promoted"}
_PENDING_STATUS = {"open", "candidate", "progressing", "recorded"}


def tier_of(note: dict[str, Any]) -> str:
    """Assign T1-T4 from the note's verification state."""
    if not isinstance(note, dict):
        return "T4"
    status = str(note.get("status") or "").lower()
    try:
        confidence = float(note.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    try:
        verified = int(note.get("verified_count") or 0)
    except (TypeError, ValueError):
        verified = 0
    evidence = [str(e) for e in (note.get("evidence_refs") or []) if e]
    source = str(note.get("source") or "")
    if verified >= 2 or (status in _CONFIRMED_STATUS and confidence >= 0.8):
        return "T1"
    if verified >= 1 or (evidence and confidence >= 0.6) or (source and confidence >= 0.6):
        return "T2"
    if confidence >= 0.4 or (evidence and confidence >= 0.3):
        return "T3"
    return "T4"


def grade(notes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group notes by tier (T1..T4)."""
    groups: dict[str, list[dict[str, Any]]] = {"T1": [], "T2": [], "T3": [], "T4": []}
    for n in notes or []:
        groups.setdefault(tier_of(n), []).append(n)
    return groups


def _line(n: dict[str, Any], label: str) -> str:
    content = str(n.get("insight") or n.get("content") or "")[:130]
    return f"[{label}·{n.get('type','note')}] {content}"


def tiered_inject(notes: list[dict[str, Any]], budget: int = 2500) -> str:
    """Render a knowledge-tiered prompt segment: T1/T2 as trusted facts, T3/T4
    explicitly flagged as unverified (reference only)."""
    groups = grade(notes)
    blocks: list[str] = []
    used = 0
    for tier, label in (("T1", "已验证事实（多次确认，可信）"),
                        ("T2", "已单次验证（证据确凿）"),
                        ("T3", "待验证（单源/待定，仅参考）"),
                        ("T4", "假设/推断（无证据，仅作启发）")):
        rows = groups.get(tier) or []
        if not rows:
            continue
        lines = [_line(n, label) for n in rows[:6]]
        block = "【知识分级·{}】\n".format(label) + "\n".join(lines)
        if used + len(block) > budget and blocks:
            blocks.append("【知识分级】其余 {} 条低等级知识省略，完整库可查 notes.jsonl".format(len(rows)))
            break
        used += len(block)
        blocks.append(block)
    if not blocks:
        return ""
    return "\n".join(blocks)


def tier_counts(notes: list[dict[str, Any]]) -> dict[str, int]:
    groups = grade(notes)
    return {t: len(groups[t]) for t in ("T1", "T2", "T3", "T4")}
