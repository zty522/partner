"""DiVE-style world-dynamics ledger (EMNLP 2024 Findings, 2024.findings-emnlp.202).

DiVE = Discover, Verify, Evolve (Sun, Shi, Cote, Berseth, Yuan, Liu):
  - Discoverer extracts world dynamics from a small number of demonstrations;
  - Verifier filters unreliable candidates;
  - Evolver merges validated dynamics into a reusable rule set and, from
    multiple validated dynamics under one condition, evolves a more general one.

Here every evolution decision in promotion_decide becomes one "demonstration":
the candidate's causal hypothesis (cause_effect), the validation condition, and
the real evidence files.  Dynamics survive only when evidence exists and no
contradictory dynamic (same condition, different effect) is already known;
repeated validations accumulate verified_count instead of duplicating rows.

Deterministic and LLM-free.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_LEDGER_NAME = "world_dynamics.json"


def _ledger_path(workspace: str) -> Path:
    return (Path(workspace) / "state" / "application" / "calibration" / _LEDGER_NAME)


def load(workspace: str) -> dict[str, Any]:
    """Load the world-dynamics ledger (empty ledger when absent/corrupt)."""
    path = _ledger_path(workspace)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("dynamics"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"dynamics": []}


def _save(workspace: str, data: dict[str, Any]) -> None:
    path = _ledger_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _norm(text: Any) -> str:
    s = str(text or "").strip()
    return " ".join(s.split())


def _key(cause_effect: str, condition: str) -> str:
    return _norm(cause_effect) + "||" + _norm(condition)


def discover(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Discover candidate dynamics from a small number of demonstrations.

    Each sample: {cause_effect, condition, evidence (list[str] | str),
    demo_id}.  Candidates with the same cause_effect+condition are merged
    (first evidence + demo_id kept, later demo_ids appended).
    """
    candidates: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        cause = _norm(sample.get("cause_effect"))
        condition = _norm(sample.get("condition"))
        if not cause or not condition:
            continue
        ev = sample.get("evidence") or []
        if isinstance(ev, str):
            ev = [ev]
        key = _key(cause, condition)
        if key in seen:
            idx = seen[key]
            existing = candidates[idx]
            merged = list(dict.fromkeys((existing.get("evidence") or []) + list(ev)))
            existing["evidence"] = merged
            demo = str(sample.get("demo_id") or "")
            if demo and demo not in (existing.get("demo_ids") or []):
                existing.setdefault("demo_ids", []).append(demo)
            continue
        seen[key] = len(candidates)
        candidates.append({
            "cause_effect": cause,
            "condition": condition,
            "evidence": list(dict.fromkeys(ev)),
            "demo_ids": [str(sample.get("demo_id") or "")] if sample.get("demo_id") else [],
        })
    return candidates


def verify(candidates: list[dict[str, Any]], known: list[dict[str, Any]],
           workspace: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Verifier: keep only candidates with real evidence that do not
    contradict an existing dynamic (same condition, different effect)."""
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    by_condition: dict[str, str] = {}
    for d in known or []:
        cond = _norm(d.get("condition"))
        if cond:
            by_condition.setdefault(cond, _norm(d.get("cause_effect")))
    for c in candidates or []:
        reason = ""
        ev = [str(e) for e in (c.get("evidence") or []) if e]
        if not ev:
            reason = "无验证证据（Verifier 拒绝不可验证候选）"
        elif workspace:
            exist = [e for e in ev if Path(e).is_file()]
            if not exist:
                reason = "证据文件不存在（Verifier 拒绝）"
        cond = _norm(c.get("condition"))
        known_effect = by_condition.get(cond)
        if not reason and known_effect and known_effect != _norm(c.get("cause_effect")):
            reason = ("与既有动力学冲突（同条件 %s 已有不同效应 %s）"
                      % (cond, known_effect))
        if reason:
            rejected.append({**c, "reject_reason": reason})
        else:
            accepted.append(c)
    return accepted, rejected


def evolve(workspace: str, accepted: list[dict[str, Any]],
           known: list[dict[str, Any]], source: str = "",
           tag: str = "evolution_round") -> dict[str, Any]:
    """Evolver: merge accepted dynamics into the ledger.

    Same cause_effect+condition as a known dynamic -> verified_count+1 and the
    new evidence ids appended (no duplicate row).  New dynamic -> appended with
    verified_count=1, generation=1.  When several accepted dynamics share one
    condition, the condition-level abstract rule is marked evolved=True
    (generation+1 relative to the oldest member).
    """
    data = {"dynamics": list(known or [])}
    existing = {_key(d.get("cause_effect"), d.get("condition")): d
                for d in data["dynamics"]}
    cond_stats: dict[str, list[int]] = {}
    for d in data["dynamics"]:
        cond = _norm(d.get("condition"))
        if cond:
            s = cond_stats.setdefault(cond, [0, 0])
            s[0] += 1
            s[1] += int(d.get("verified_count") or 1)
    added = 0
    bumped = 0
    for c in accepted or []:
        key = _key(c.get("cause_effect"), c.get("condition"))
        ev = [str(e) for e in (c.get("evidence") or []) if e]
        cond = _norm(c.get("condition"))
        if key in existing:
            d = existing[key]
            d["verified_count"] = int(d.get("verified_count") or 0) + 1
            merged = list(dict.fromkeys((d.get("evidence") or []) + ev))
            d["evidence"] = merged
            src = str(source or "")
            if src and src not in (d.get("sources") or []):
                d.setdefault("sources", []).append(src)
            bumped += 1
        else:
            d = {
                "cause_effect": _norm(c.get("cause_effect")),
                "condition": cond,
                "evidence": ev,
                "verified_count": 1,
                "generation": 1,
                "sources": [str(source)] if source else [],
                "tag": tag,
            }
            data["dynamics"].append(d)
            existing[key] = d
            added += 1
    # Recompute condition stats after the merge.
    cond_stats = {}
    for d in data["dynamics"]:
        cond = _norm(d.get("condition"))
        if cond:
            s = cond_stats.setdefault(cond, [0, 0])
            s[0] += 1
            s[1] += int(d.get("verified_count") or 1)
    # Condition-level evolution: a condition with >=2 distinct validated
    # dynamics (>=3 total verifications) evolves to a more general rule —
    # members are marked evolved and their generation advances to >=2.
    for cond, (distinct, total_v) in cond_stats.items():
        if distinct >= 2 and total_v >= 3:
            for d in data["dynamics"]:
                if _norm(d.get("condition")) == cond:
                    d["evolved"] = True
                    d["evolved_generation"] = max(int(d.get("generation") or 1), 2)
                    d["generation"] = max(int(d.get("generation") or 1), 2)
    _save(workspace, data)
    return {"dynamics_total": len(data["dynamics"]), "added": added,
            "bumped": bumped, "tag": tag, "ledger": _LEDGER_NAME}
