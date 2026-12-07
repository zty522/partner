"""Rule compression via max-coverage pruning (F1, WALL-E, arXiv 2410.07484).

WALL-E (World Alignment by Rule Learning) keeps the rule set minimal by
pruning: at each iteration it selects the rule covering the most remaining
mispredicted transitions and repeats until the rule budget is reached — a
greedy approximation of maximum coverage.  Its agent then reasons with only a
few principal rules instead of verbose buffered trajectories (60-80% tokens,
fewer replanning rounds).

Here the "rules" are the distilled insight/lesson rules in mind_lab notes, and
the "mispredicted transitions" are the recent failure/mismatch scenes (e.g.
lookahead mismatches, failed executes).  F1 compresses the rule set injected
into the run context: only the compact sub-set covering the most failure scenes
is injected, with coverage disclosed.

Deterministic and LLM-free.
"""
from __future__ import annotations

import re
from typing import Any

DEFAULT_BUDGET = 4


def _tokens(text: str) -> set[str]:
    raw = str(text or "").lower()
    toks = {t for t in re.split(r"[^\w\u4e00-\u9fff]+", raw) if len(t) >= 2}
    # CJK 2-gram sliding window: "消息数字与" and "消息数字绑定" share {消息数,息数字}
    for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(seg) < 2:
            continue
        for i in range(len(seg) - 1):
            toks.add(seg[i:i + 2])
    return toks


def _rule_condition(rule: dict[str, Any]) -> str:
    # condition carriers: tags / condition / scene / content
    return " ".join([
        str(rule.get("condition") or ""),
        str(rule.get("scene") or ""),
        " ".join(str(t) for t in (rule.get("tags") or [])),
        str(rule.get("content") or rule.get("insight") or ""),
    ])


def coverage(rule: dict[str, Any], scene: str) -> bool:
    """True when the rule's condition tokens overlap the failure scene tokens."""
    rc = _tokens(_rule_condition(rule))
    sc = _tokens(scene)
    if not rc or not sc:
        return False
    return bool(rc & sc)


def prune_max_coverage(rules: list[dict[str, Any]], scenes: list[str],
                       budget: int = DEFAULT_BUDGET) -> dict[str, Any]:
    """Greedy maximum-coverage pruning (WALL-E): repeatedly pick the rule that
    covers the most remaining uncovered failure scenes until the budget is
    reached or nothing more can be covered.

    Returns {selected, excluded, covered_scenes, uncovered_scenes,
             covered_count, uncovered_count, total_scenes, budget}.
    """
    selected: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    remaining_scenes = [s for s in scenes if s]
    seen = {id(r): False for r in rules}
    for _ in range(max(0, int(budget))):
        best = None
        best_cover: set[int] = set()
        for r in rules:
            if seen.get(id(r), False):
                continue
            cover = {i for i, s in enumerate(remaining_scenes) if coverage(r, s)}
            if len(cover) > len(best_cover):
                best, best_cover = r, cover
        if best is None or not best_cover:
            break
        selected.append(best)
        seen[id(best)] = True
        remaining_scenes = [s for i, s in enumerate(remaining_scenes) if i not in best_cover]
    excluded = [r for r in rules if not seen.get(id(r), False)]
    covered_count = len(scenes) - len(remaining_scenes)
    return {
        "selected": selected,
        "excluded": excluded,
        "covered_scenes": [s for s in scenes if any(coverage(r, s) for r in selected)],
        "uncovered_scenes": remaining_scenes,
        "covered_count": covered_count,
        "uncovered_count": len(remaining_scenes),
        "total_scenes": len(scenes),
        "budget": int(budget),
    }


def inject(rules: list[dict[str, Any]], scenes: list[str],
           budget: int = DEFAULT_BUDGET) -> str:
    """Render the compressed principal-rule prompt segment (WALL-E style)."""
    res = prune_max_coverage(rules, scenes, budget)
    if not res["selected"]:
        return ""
    lines = ["【规则压缩·主规则集（WALL-E 最大覆盖剪枝）】仅注入覆盖最多失败场景的"
             "{} 条主规则（覆盖 {}/{} 失败场景，{} 条冗余规则省略）：".format(
                 len(res["selected"]), res["covered_count"], res["total_scenes"],
                 len(res["excluded"]))]
    for r in res["selected"]:
        text = str(r.get("insight") or r.get("content") or "")[:150]
        lines.append("- " + text)
    return "\n".join(lines[:10])
