"""Derive candidate skills from the evidence ledger — never hand-written.

The old path was inverted: ``candidate_skills.register_candidate_skill``
demanded ``source_episode_ids`` / ``success_criteria`` / ``applicability`` /
a ready ``execution_contract``, but nothing ever produced those values, so the
``candidate_skills`` directory stayed absent (verified 2026-11-05: 0 rows).

This module closes the gap by deriving a candidate *only* from ledger rows
that already passed the strict write contract:

* the same ``target`` shows an above-noise gain on at least ``min_episodes``
  independent accepted episodes;
* every episode reports the same metric and the same direction (mixed metrics
  cannot be summed into one claim);
* the target maps to a real event handler, so ``execution_contract`` is
  ``ready`` by construction rather than by assertion;
* the instance id comes from the episode itself — never a hard-coded default.

``success_criteria`` is emitted as an machine-checkable expression string plus
a structured ``success_criteria_expr`` dict, so "the skill worked" is decided
by comparing numbers, not by reading prose.

Deterministic and LLM-free.  ``derive()`` is dry-run unless ``apply=True``.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

from . import evidence_ledger

_EVENT_TARGET = re.compile(r"partner/events/([A-Za-z0-9_]+)\.py:([A-Za-z0-9_]+)")


def target_to_event_type(target: str) -> str:
    """``partner/events/presentation.py:render_pdf`` -> ``presentation.render_pdf``."""
    match = _EVENT_TARGET.search(str(target or ""))
    if match:
        return "%s.%s" % (match.group(1), match.group(2))
    return ""


def _threshold(before: float, min_delta: float, noise_band: float, direction: str) -> float:
    step = max(abs(min_delta), abs(noise_band))
    value = before + step if direction == "higher_is_better" else before - step
    return round(value, 6)


def _instance_ids(rows: list[Mapping[str, Any]]) -> list[str]:
    ids = sorted({str(r.get("instance_id") or "").strip() for r in rows} - {""})
    return ids


def build_payload(workspace: str, group: Mapping[str, Any],
                  evaluation_plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rows: list[Mapping[str, Any]] = list(group.get("episodes") or [])
    target = str(group.get("target") or "")
    metric = str(group.get("metric_name") or "")
    direction = str(group.get("direction") or "")
    before = float(rows[0].get("metric_before") or 0.0)
    min_delta = float(group.get("min_delta") or 0.0)
    band = float(group.get("noise_band") or 0.0)
    threshold = _threshold(before, min_delta, band, direction)
    comparator = ">=" if direction == "higher_is_better" else "<="
    event_type = target_to_event_type(target)
    instances = _instance_ids(rows)
    flows = sorted({str(r.get("flow_type") or r.get("flow_id") or "").strip()
                    for r in rows} - {""})
    domains = sorted({str(r.get("domain") or "").strip() for r in rows} - {""})
    applicability = ["flow_type=%s" % f for f in flows] + ["domain=%s" % d for d in domains]
    plan = dict(evaluation_plan or {})
    plan.setdefault("kind", "paired_replay")
    plan.setdefault("repeat", 10)
    plan.setdefault("metric", "selection_consistency")
    plan.setdefault("min_consistency", 0.9)
    expr = {
        "metric": metric,
        "comparator": comparator,
        "threshold": threshold,
        "baseline": before,
        "direction": direction,
        "noise_band": band,
        "status": "ready" if (event_type and instances and applicability) else "not_ready",
    }
    candidate_id = "derived_" + hashlib.sha256(
        ("|".join((target, metric, direction))).encode("utf-8")).hexdigest()[:16]
    return {
        "candidate_id": candidate_id,
        "title": "derived:%s:%s" % (event_type or target, metric),
        "status": "candidate",
        "artifact_type": "derived_from_ledger",
        "strategy_id": candidate_id,
        "source_episode_ids": [str(r.get("episode_id") or "") for r in rows],
        "failure_classes": sorted({str(r.get("reject_reason") or "") for r in rows} - {""}),
        "applicability": applicability or ["flow_type=unknown"],
        "intervention": str(rows[-1].get("hypothesis") or "")[:200],
        "execution_contract": {
            "ready": bool(event_type and instances and applicability),
            "kind": "event",
            "event_type": event_type,
            "allowed_instances": instances,
        },
        "evaluation_contract": {
            "ready": bool(event_type and instances),
            "kind": "event",
            "event_type": event_type,
            "allowed_instances": instances,
        },
        "success_criteria": [
            "%s %s %s (%s, baseline=%s, noise_band=%s, derived_from=%d episodes)"
            % (metric, comparator, threshold, direction, before, band, len(rows))
        ],
        "success_criteria_expr": expr,
        "evaluation_plan": plan,
        "derived_from_ledger": True,
        "last_positive_gain_at": str(group.get("last_at") or ""),
        "rollback": "restore previous event handler implementation; ledger rows are append-only",
    }


def derive(workspace: str, *, min_episodes: int = 2, apply: bool = False,
           evaluation_plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Scan the ledger and (optionally) register derived candidate skills."""
    groups = evidence_ledger.targets_with_stable_gain(workspace, min_episodes=min_episodes)
    results: list[dict[str, Any]] = []
    for group in groups:
        payload = build_payload(workspace, group, evaluation_plan)
        ready = bool((payload.get("execution_contract") or {}).get("ready"))
        item = {
            "candidate_id": payload["candidate_id"],
            "target": group.get("target"),
            "event_type": (payload.get("execution_contract") or {}).get("event_type"),
            "episodes": len(group.get("episode_ids") or []),
            "metric": payload["success_criteria_expr"]["metric"],
            "threshold": payload["success_criteria_expr"]["threshold"],
            "applicability": payload["applicability"],
            "ready": ready,
            "registered": False,
        }
        if not ready:
            item["skip_reason"] = (
                "cannot resolve event_type/allowed_instances from the ledger rows; "
                "refusing to invent an execution contract")
        elif apply:
            from partner.governance.candidate_skills import register_candidate_skill
            outcome = register_candidate_skill(workspace, payload)
            item["registered"] = bool(outcome.get("ok"))
            item["path"] = outcome.get("path", "")
            item["status"] = outcome.get("status", "")
        results.append(item)
    return {
        "workspace": str(workspace),
        "min_episodes": int(min_episodes),
        "applied": bool(apply),
        "groups_found": len(groups),
        "candidates": results,
    }


def _cli() -> int:
    import argparse
    import json as _json

    parser = argparse.ArgumentParser(description="derive candidate skills from the evidence ledger")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--min-episodes", type=int, default=2)
    parser.add_argument("--apply", action="store_true", help="actually register (default: dry run)")
    args = parser.parse_args()
    result = derive(args.workspace, min_episodes=args.min_episodes, apply=args.apply)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if (not result["candidates"] or not args.apply) else (
        0 if all(c.get("registered") for c in result["candidates"]) else 1)


if __name__ == "__main__":
    raise SystemExit(_cli())
