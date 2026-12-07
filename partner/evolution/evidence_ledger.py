"""Append-only evolution evidence ledger (证据账本).

One row per evolution episode. A row is *rejected at write time* when its
evidence is not checkable:

* ``hypothesis`` empty or too vague to be falsified;
* ``delta`` missing, or derived from missing metrics;
* ``cost`` block without any measured resource (tokens / calls / latency);
* ``evidence_refs`` empty;
* ``accepted=True`` carrying a reject reason (or ``accepted=False`` carrying
  none).

Rationale (from the RRSI reading + the 2026-11 audit): the old pipeline wrote
``self_evolution`` jobs whose ``semantic_output`` was ``{}`` and whose
foresight rows carried empty ``expected_effect``; nothing downstream could
tell "no improvement" from "no measurement".  The ledger makes that
distinction structural: an unmeasurable episode cannot be recorded, so it
cannot later be used to justify promoting a skill.

Distinct from ``episodic_memory`` (which is a narrative memory retrieved by
keyword overlap and injected into prompts).  The ledger is numeric and
audit-only; it is never injected into an LLM prompt.

Deterministic and LLM-free.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

_LEDGER_NAME = "evolution_evidence_ledger.jsonl"

# Words that make a hypothesis falsifiable: a comparison, an invariance claim,
# or an explicit predicate.  A hypothesis without any of these is a slogan
# ("优化了 prompt") and cannot be checked afterwards.
_FALSIFIABLE_MARKERS = (
    "不低于", "不高于", "不降低", "不增加", "不影响", "不改变", "保持", "消除",
    "降低", "提高", "减少", "增加", "超过", "低于", "高于", "等于", "一致",
    "稳定", "复现", "可复现", "≥", "≤", ">=", "<=", "==", ">", "<",
)

_MIN_HYPOTHESIS_CHARS = 12
_MIN_EFFECT_CHARS = 6
_COST_KEYS = ("tokens", "calls", "latency_s")


def ledger_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "application" / "calibration" / _LEDGER_NAME


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_float(value: Any, name: str) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _check_hypothesis(text: str) -> str:
    body = str(text or "").strip()
    if len(body) < _MIN_HYPOTHESIS_CHARS:
        raise ValueError(
            f"hypothesis too short ({len(body)} chars, need >= {_MIN_HYPOTHESIS_CHARS}): {body!r}")
    if not any(marker in body for marker in _FALSIFIABLE_MARKERS):
        raise ValueError(
            "hypothesis is not falsifiable (no comparison/invariance marker). "
            f"Got {body!r}; state what should change and what should NOT change.")
    return body


def _check_cost(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping):
        raise ValueError("cost must be a mapping with tokens/calls/latency_s")
    out: dict[str, float] = {}
    for key in _COST_KEYS:
        if key in value and value[key] is not None:
            out[key] = _as_float(value[key], f"cost.{key}")
    if not out:
        raise ValueError("cost must measure at least one of tokens/calls/latency_s")
    if not any(v > 0 for v in out.values()):
        raise ValueError("cost values are all zero — an unmeasured episode cannot claim a gain")
    return out


def directed_delta(before: float, after: float, direction: str) -> float:
    """Positive always means *improvement*, whatever the metric polarity."""
    if direction not in {"higher_is_better", "lower_is_better"}:
        raise ValueError(f"invalid direction: {direction!r}")
    return after - before if direction == "higher_is_better" else before - after


def record(
    workspace: str,
    *,
    target: str,
    hypothesis: str,
    metric_name: str,
    metric_before: Any,
    metric_after: Any,
    direction: str,
    cost: Mapping[str, Any],
    accepted: bool,
    evidence_refs: Iterable[str],
    reject_reason: str = "",
    noise_band: Any = 0.0,
    job_id: str = "",
    flow_id: str = "",
    flow_type: str = "",
    domain: str = "",
    instance_id: str = "",
    diff_sha256: str = "",
    episode_id: str = "",
    tags: Iterable[str] = (),
) -> dict[str, Any]:
    """Append one measurable episode.  Raises ``ValueError`` on unmeasurable input."""
    target_id = str(target or "").strip()
    if not target_id:
        raise ValueError("target must name what was changed (path:symbol)")
    body = _check_hypothesis(hypothesis)
    name = str(metric_name or "").strip()
    if not name:
        raise ValueError("metric_name must not be empty")
    before = _as_float(metric_before, "metric_before")
    after = _as_float(metric_after, "metric_after")
    delta = directed_delta(before, after, direction)
    band = _as_float(noise_band, "noise_band")
    if band < 0:
        raise ValueError("noise_band must be >= 0")
    costs = _check_cost(cost)
    refs = [str(r).strip() for r in (evidence_refs or []) if str(r).strip()]
    if not refs:
        raise ValueError("evidence_refs must not be empty — a claim needs a traceable artifact")
    is_accepted = bool(accepted)
    reason = str(reject_reason or "").strip()
    if is_accepted and reason:
        raise ValueError("accepted=True cannot carry reject_reason")
    if not is_accepted and not reason:
        raise ValueError("accepted=False must state reject_reason")
    # A gain inside the measured noise band is not a gain.
    above_noise = bool(delta > band) if is_accepted else False

    row = {
        "schema_version": 1,
        "episode_id": str(episode_id).strip() or ("ep_" + hashlib.sha256(
            ("|".join((target_id, name, str(before), str(after), _now()))
             ).encode("utf-8")).hexdigest()[:20]),
        "job_id": str(job_id or ""),
        "flow_id": str(flow_id or ""),
        "flow_type": str(flow_type or ""),
        "domain": str(domain or ""),
        "instance_id": str(instance_id or ""),
        "target": target_id,
        "hypothesis": body,
        "diff_sha256": str(diff_sha256 or ""),
        "metric_name": name,
        "metric_before": before,
        "metric_after": after,
        "direction": direction,
        "delta": delta,
        "noise_band": band,
        "delta_over_noise": round(delta / band, 6) if band > 0 else None,
        "above_noise": above_noise,
        "cost": costs,
        "accepted": is_accepted,
        "reject_reason": reason,
        "evidence_refs": refs[:8],
        "tags": [str(t) for t in (tags or []) if str(t)],
        "occurred_at": _now(),
    }
    path = ledger_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def load(workspace: str) -> list[dict[str, Any]]:
    path = ledger_path(workspace)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def audit_integrity(workspace: str) -> dict[str, Any]:
    """How many persisted rows would be rejected by today's contract."""
    path = ledger_path(workspace)
    bad: list[dict[str, str]] = []
    rows = load(workspace)
    if not path.exists():
        return {"rows": 0, "invalid": 0, "invalid_rows": [], "path": str(path)}
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad.append({"line": str(line_no), "error": "unparsable_json"})
            continue
        try:
            _check_hypothesis(str(row.get("hypothesis") or ""))
            if str(row.get("metric_name") or "").strip() == "":
                raise ValueError("metric_name empty")
            if row.get("delta") is None:
                raise ValueError("delta missing")
            _check_cost(row.get("cost"))
            if not (row.get("evidence_refs") or []):
                raise ValueError("evidence_refs empty")
            if row.get("accepted") and str(row.get("reject_reason") or "").strip():
                raise ValueError("accepted row carries reject_reason")
            if row.get("accepted") is False and not str(row.get("reject_reason") or "").strip():
                raise ValueError("rejected row has no reason")
        except ValueError as exc:
            bad.append({"line": str(line_no), "error": str(exc)[:120]})
    return {"rows": len(rows), "invalid": len(bad), "invalid_rows": bad, "path": str(path)}


def _total_cost(rows: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    total = {"tokens": 0.0, "calls": 0.0, "latency_s": 0.0}
    for row in rows:
        for key in _COST_KEYS:
            value = (row.get("cost") or {}).get(key)
            if value is not None:
                total[key] += float(value)
    return {k: round(v, 3) for k, v in total.items()}


def summary(workspace: str) -> dict[str, Any]:
    rows = load(workspace)
    accepted = [r for r in rows if r.get("accepted")]
    effective = [r for r in accepted if r.get("above_noise")]
    targets: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("target") or "")
        bucket = targets.setdefault(key, {"episodes": 0, "accepted": 0, "effective": 0,
                                          "delta_sum": 0.0, "last_at": ""})
        bucket["episodes"] += 1
        if row.get("accepted"):
            bucket["accepted"] += 1
            bucket["delta_sum"] += float(row.get("delta") or 0.0)
        if row.get("accepted") and row.get("above_noise"):
            bucket["effective"] += 1
        bucket["last_at"] = max(str(bucket["last_at"]), str(row.get("occurred_at") or ""))
    for bucket in targets.values():
        bucket["delta_sum"] = round(bucket["delta_sum"], 6)
    return {
        "rows": len(rows),
        "accepted": len(accepted),
        "rejected": len(rows) - len(accepted),
        "effective": len(effective),
        "accept_rate": round(len(accepted) / len(rows), 4) if rows else None,
        "cost_total": _total_cost(rows),
        "cost_per_effective": (
            round((_total_cost(rows)["tokens"] / len(effective)), 3) if effective else None),
        "targets": targets,
        "path": str(ledger_path(workspace)),
    }


def targets_with_stable_gain(workspace: str, min_episodes: int = 2) -> list[dict[str, Any]]:
    """Targets whose accepted episodes show the *same* above-noise direction.

    This is the only admission rule for deriving a candidate skill: one lucky
    episode is not knowledge, and two episodes that disagree cancel out.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in load(workspace):
        if not row.get("accepted") or not row.get("above_noise"):
            continue
        groups.setdefault(str(row.get("target") or ""), []).append(row)
    out: list[dict[str, Any]] = []
    for target, rows in groups.items():
        if len(rows) < int(min_episodes):
            continue
        deltas = [float(r.get("delta") or 0.0) for r in rows]
        if not all(d > 0 for d in deltas):
            continue
        metrics = {str(r.get("metric_name") or "") for r in rows}
        if len(metrics) != 1:
            # Different metrics cannot be summed into one claim.
            continue
        out.append({
            "target": target,
            "episodes": rows,
            "episode_ids": [str(r.get("episode_id") or "") for r in rows],
            "metric_name": metrics.pop(),
            "direction": str(rows[-1].get("direction") or ""),
            "min_delta": min(deltas),
            "max_delta": max(deltas),
            "noise_band": max(float(r.get("noise_band") or 0.0) for r in rows),
            "last_at": max(str(r.get("occurred_at") or "") for r in rows),
        })
    return out
