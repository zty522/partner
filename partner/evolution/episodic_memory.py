"""Episodic memory channel (B1, partner-native; complements mind_lab notes).

An episode is one real executed turn: the scene/context, the action taken, the
outcome (success/failure + metrics), the evidence files, and the lesson.  This
is the deterministic "what actually happened before" memory: retrieved by
keyword overlap + recency and injected into the run context so a similar scene
can reuse the proven action (or avoid the failed one).

Distinct from mind_lab notes (judgment ledger, LLM-written): episodes are
recorded from real execution traces/outcomes and stay append-only.

Deterministic and LLM-free.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LEDGER_NAME = "episodic_memory.jsonl"


def _ledger_path(workspace: str) -> Path:
    return (Path(workspace) / "state" / "application" / "calibration" / _LEDGER_NAME)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tokens(text: str) -> set[str]:
    raw = str(text or "").lower()
    toks = {t for t in re.split(r"[^\w\u4e00-\u9fff]+", raw) if len(t) >= 2}
    # CJK 2-gram sliding window (robust to segmentation differences)
    for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(seg) < 2:
            continue
        for i in range(len(seg) - 1):
            toks.add(seg[i:i + 2])
    return toks


def record(workspace: str, *, scene: str, action: str, outcome: str,
           evidence: list[str] | None = None, lesson: str = "",
           tags: list[str] | None = None, success: bool | None = None,
           episode_id: str | None = None) -> dict[str, Any]:
    """Append one real episode to the episodic memory JSONL."""
    path = _ledger_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    ep = {
        "id": episode_id or ("ep_" + _now().replace("-", "").replace(":", "").replace("T", "").replace("Z", "")),
        "scene": str(scene),
        "action": str(action),
        "outcome": str(outcome),
        "evidence": [str(e) for e in (evidence or []) if e],
        "lesson": str(lesson),
        "tags": [str(t) for t in (tags or [])],
        "success": success,
        "occurred_at": _now(),
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(ep, ensure_ascii=False) + "\n")
    return ep


def load(workspace: str) -> list[dict[str, Any]]:
    path = _ledger_path(workspace)
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def retrieve(workspace: str, query: str, k: int = 3) -> list[dict[str, Any]]:
    """Top-k episodes by scene/action/lesson/tag token overlap, recency tiebreak."""
    q = _tokens(query)
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for i, ep in enumerate(load(workspace)):
        fields = " ".join([ep.get("scene", ""), ep.get("action", ""),
                           ep.get("lesson", ""), " ".join(ep.get("tags") or [])])
        toks = _tokens(fields)
        if not q or not toks:
            score = 0.0
        else:
            score = len(q & toks) / max(len(q), 1)
        scored.append((score, -i, ep))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [ep for _, _, ep in scored[: max(0, int(k))] if ep.get("scene")]


def injection(workspace: str, query: str, k: int = 3) -> str:
    """Render the episodic-memory prompt segment (empty when no match)."""
    eps = retrieve(workspace, query, k)
    if not eps:
        return ""
    lines = ["【情景记忆·真实执行过】以下场景此前真实执行过，动作与结果可复用："]
    for ep in eps:
        tag = "成功" if ep.get("success") is True else ("失败" if ep.get("success") is False else "结果")
        lines.append("- 场景：{}（{}）；动作：{}；结果：{}".format(
            str(ep.get("scene"))[:120], tag, str(ep.get("action"))[:120],
            str(ep.get("outcome"))[:140]))
        if ep.get("lesson"):
            lines.append("  教训：{}".format(str(ep["lesson"])[:120]))
    return "\n".join(lines[:12])
