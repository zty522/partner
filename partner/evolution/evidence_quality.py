"""Evidence quality: the four properties that replace a single score.

Why not a score: a benchmark average is a *projection* of evidence.  RRSI's
ablation table shows the failure mode concretely — unregularised evolution
scored 92.8 on the evolve set (vs 89.4 for H0) while OOD fell to 40.3 (vs
39.7) and cost rose 57%.  Higher score, worse effect, higher cost, all at once.
Exactly the phenomenon the user described as "指标好了效果又不一定好".

So this module never emits a single number.  It computes four properties from
records that already exist, and each one is *decomposable* back to the effect
it measures:

``R`` representativeness — does the gain hold outside the derivation domain?
``S`` stability         — does the same input twice give the same answer?
``I`` independence      — can the object being judged edit its own judge?
``C`` affordability     — what does one accepted improvement cost?

A property with no data returns ``status="insufficient"`` — never zero.  Treating
"unknown" as "zero" is how a system convinces itself it has evidence.

Deterministic and LLM-free.
"""
from __future__ import annotations

import json
import math
import statistics
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import evidence_ledger

_POLICY_PATH = Path("state") / "governance" / "evidence_policy.json"
_DEFAULT_POLICY = {
    "beta0": 0.02,        # tolerated relative cost increase with no score gain
    "beta1": 1.5,         # allowed relative cost increase per unit of gain
    "green": 0.8,
    "yellow": 0.5,
    "min_delta_multiple": 1.0,   # delta must exceed this multiple of the noise band
    "policy_source": "human-set default (partner/evolution/evidence_quality.py)",
}
_VERIFIER_NODE_MARKERS = ("verify", "delivery_ack", "close", "audit")


def load_policy(workspace: str) -> dict[str, Any]:
    """Cost/noise prices are *priced by a human*, never learned by the system."""
    path = Path(workspace) / _POLICY_PATH
    policy = dict(_DEFAULT_POLICY)
    try:
        override = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(override, dict):
            for key, value in override.items():
                if key in ("beta0", "beta1", "green", "yellow", "min_delta_multiple"):
                    policy[key] = float(value)
                elif key == "policy_source":
                    policy[key] = str(value)
    except (OSError, ValueError, TypeError):
        pass
    policy["policy_path"] = str(path)
    policy["loaded_from_file"] = path.exists()
    return policy


def _light(flags: Mapping[str, str]) -> str:
    known = [v for v in flags.values() if v in {"green", "yellow", "red"}]
    if "red" in known:
        return "red"
    if "yellow" in known:
        return "yellow"
    if len(known) >= 2 and "green" in known:
        return "green"
    return "unknown"


def _grade(value: float | None, policy: Mapping[str, Any], *, higher_is_better: bool = True) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "insufficient"
    green = float(policy.get("green") or 0.8)
    yellow = float(policy.get("yellow") or 0.5)
    if not higher_is_better:
        value = 1.0 - value
    if value >= green:
        return "green"
    if value >= yellow:
        return "yellow"
    return "red"


def estimate_noise_band(workspace: str, target: str = "") -> dict[str, Any]:
    """Empirical delta dispersion: the resolution of the measuring instrument.

    Uses repeated deltas on the same target.  With fewer than two measurable
    episodes this returns ``insufficient`` rather than a fake zero — an
    unmeasured noise band is how "matched: true" happened in the old
    foresight ledger.
    """
    rows = [r for r in evidence_ledger.load(workspace)
            if (not target or str(r.get("target") or "") == target)
            and r.get("delta") is not None]
    if len(rows) < 2:
        return {"status": "insufficient", "value": None, "n": len(rows),
                "detail": "need >=2 measurable episodes on the same target"}
    deltas = [float(r["delta"]) for r in rows]
    stdev = statistics.stdev(deltas) if len(deltas) > 1 else 0.0
    return {"status": "ok", "value": round(stdev, 6), "mean": round(statistics.mean(deltas), 6),
            "n": len(deltas), "detail": "stdev of repeated deltas on the same target"}


def verifier_modules(workspace: str = "") -> dict[str, Any]:
    """Which event modules own verification nodes (the judge's home)."""
    try:
        from partner.event_flows.registry import build_flow_registry
        registry = build_flow_registry(workspace or None)
    except Exception as exc:  # noqa: BLE001 - registry import must not break metrics
        return {"status": "insufficient", "modules": [], "detail": str(exc)[:120]}
    modules: set[str] = set()
    flows: list[str] = []
    for name in registry.names():
        try:
            flow = registry.get(name)
        except Exception:  # noqa: BLE001
            continue
        hit = False
        for node in getattr(flow, "nodes", ()):
            nid = str(getattr(node, "node_id", "") or "")
            event = str(getattr(node, "event_type", "") or "")
            if any(marker in nid for marker in _VERIFIER_NODE_MARKERS) or \
                    any(marker in event for marker in _VERIFIER_NODE_MARKERS):
                module = event.split(".")[0].strip()
                if module:
                    modules.add(module)
                    hit = True
        if hit:
            flows.append(name)
    return {"status": "ok" if modules else "insufficient",
            "modules": sorted(modules), "flows": flows}


def independence(target: str, verifiers: Mapping[str, Any]) -> dict[str, Any]:
    """1.0 = the judged object cannot edit its judge; 0 = same module."""
    mods = list(verifiers.get("modules") or [])
    if not mods:
        return {"status": "insufficient", "value": None,
                "detail": "no verifier module resolved from the flow registry"}
    target_module = ""
    if "partner/events/" in str(target):
        tail = str(target).split("partner/events/", 1)[1]
        target_module = tail.split(".py")[0].split("/")[0]
    if not target_module:
        return {"status": "ok", "value": 1.0,
                "detail": "target lives outside the events package; verifier cannot reach it"}
    overlap = 1.0 if target_module in set(mods) else 0.0
    return {"status": "ok", "value": round(1.0 - overlap, 4),
            "target_module": target_module, "verifier_modules": mods,
            "detail": ("target module also owns verifier nodes" if overlap
                       else "target module owns no verifier node")}


def representativeness(workspace: str, target: str) -> dict[str, Any]:
    """Gain outside the derivation domain vs inside it."""
    rows = [r for r in evidence_ledger.load(workspace)
            if str(r.get("target") or "") == target and r.get("accepted")]
    if not rows:
        return {"status": "insufficient", "value": None, "detail": "no accepted episodes"}
    derivation_domains = {str(r.get("domain") or "") for r in rows} - {""}
    outside = [r for r in rows if str(r.get("domain") or "") not in derivation_domains]
    # By definition every row's domain is inside its own set; representativeness
    # therefore needs an explicit held-out run, recorded as domain != the
    # derivation domain.  Without such a row the property is unknown, not 0.
    held_out = [r for r in evidence_ledger.load(workspace)
                if str(r.get("target") or "") == target
                and str(r.get("tags") and "held_out" or "") and "held_out" in (r.get("tags") or [])]
    inside_rate = (sum(1 for r in rows if r.get("above_noise")) / len(rows)) if rows else None
    if not held_out:
        return {"status": "insufficient", "value": None, "inside_rate": (
            round(inside_rate, 4) if inside_rate is not None else None),
                "detail": "no held-out (OOD) episode recorded for this target; "
                          "a gain on the derivation tasks alone is not generalization",
                "outside_rows": len(outside)}
    out_rate = sum(1 for r in held_out if r.get("above_noise")) / len(held_out)
    if not inside_rate:
        return {"status": "insufficient", "value": None, "outside_rate": round(out_rate, 4)}
    return {"status": "ok", "value": round(out_rate / inside_rate, 4),
            "inside_rate": round(inside_rate, 4), "outside_rate": round(out_rate, 4),
            "n_outside": len(held_out),
            "detail": "pass-rate ratio outside vs inside the derivation domain"}


def stability(workspace: str, target: str, policy: Mapping[str, Any]) -> dict[str, Any]:
    """Do repeated measurements of the same target agree?"""
    rows = [r for r in evidence_ledger.load(workspace)
            if str(r.get("target") or "") == target and r.get("delta") is not None]
    if len(rows) < 2:
        return {"status": "insufficient", "value": None, "n": len(rows),
                "detail": "need >=2 repeated measurements"}
    deltas = [float(r.get("delta") or 0.0) for r in rows]
    signs = {1 if d > 0 else (-1 if d < 0 else 0) for d in deltas}
    agreement = 1.0 if len(signs) == 1 and 0 not in signs else (
        0.5 if len(signs) == 2 and 0 in signs else 0.0)
    band = max(float(r.get("noise_band") or 0.0) for r in rows)
    multiple = float(policy.get("min_delta_multiple") or 1.0)
    decisive = sum(1 for d in deltas if abs(d) > band * multiple)
    return {"status": "ok", "value": round(agreement, 4), "n": len(rows),
            "noise_band": band, "decisive": decisive,
            "detail": "same-sign agreement across repeated measurements"}


def affordability(workspace: str, target: str, policy: Mapping[str, Any]) -> dict[str, Any]:
    """Cost rule ``ΔC_rel <= β0 + β1·ΔS_rel`` — both sides relative, same scale.

        ΔC_rel = cost per episode now vs the first measured episode
        ΔS_rel = accepted above-noise delta relative to the baseline metric value

    The first version of this function compared an absolute token count against
    a dimensionless allowance, so no real episode could ever pass.  Both
    quantities are now dimensionless, and the prices (β0, β1) are human-set in
    ``state/governance/evidence_policy.json`` — the system never learns its own
    cost tolerance.
    """
    rows = [r for r in evidence_ledger.load(workspace)
            if str(r.get("target") or "") == target]
    if not rows:
        return {"status": "insufficient", "value": None, "detail": "no episodes"}
    ordered = sorted(rows, key=lambda r: str(r.get("occurred_at") or ""))
    costs = [float((r.get("cost") or {}).get("tokens") or 0.0) for r in ordered]
    if not any(c > 0 for c in costs):
        return {"status": "insufficient", "value": None,
                "detail": "no token cost recorded; affordability is unmeasurable"}
    c_ref = costs[0] or next(c for c in costs if c > 0)
    effective = [r for r in ordered if r.get("accepted") and r.get("above_noise")]
    if not effective:
        return {"status": "insufficient", "value": None,
                "cost_per_episode": round(sum(costs) / len(costs), 3),
                "detail": "no accepted above-noise episode; nothing to price"}
    c_now = sum(costs[-len(effective):]) / len(effective)
    delta_c_rel = max(0.0, (c_now - c_ref) / c_ref) if c_ref > 0 else 0.0
    before = abs(float(effective[-1].get("metric_before") or 0.0)) or 1.0
    delta_s_rel = sum(float(r.get("delta") or 0.0) for r in effective) / len(effective) / before
    beta0 = float(policy.get("beta0") or 0.0)
    beta1 = float(policy.get("beta1") or 0.0)
    allowed = beta0 + beta1 * delta_s_rel
    admitted = delta_c_rel <= allowed
    return {"status": "ok", "value": round(delta_c_rel, 6),
            "cost_per_episode_tokens": round(c_now, 3),
            "reference_cost_tokens": round(c_ref, 3),
            "delta_s_rel": round(delta_s_rel, 6),
            "delta_c_rel": round(delta_c_rel, 6),
            "allowed_relative": round(allowed, 6),
            "beta0": beta0, "beta1": beta1,
            "admitted": admitted,
            "detail": ("%d accepted above-noise episode(s); ΔC_rel within the human-set allowance"
                       % len(effective)) if admitted else
                      ("cost rose %.1f%% while the relative gain was %.1f%% — improvement is "
                       "priced above its gain" % (delta_c_rel * 100, delta_s_rel * 100))}


def report(workspace: str, targets: Iterable[str] | None = None) -> dict[str, Any]:
    policy = load_policy(workspace)
    verifiers = verifier_modules(workspace)
    listed = list(targets or [])
    if not listed:
        listed = sorted({str(r.get("target") or "") for r in evidence_ledger.load(workspace)})
    rows: dict[str, Any] = {}
    for target in listed:
        r_prop = representativeness(workspace, target)
        s_prop = stability(workspace, target, policy)
        i_prop = independence(target, verifiers)
        c_prop = affordability(workspace, target, policy)
        flags = {
            "R": _grade(r_prop.get("value") if r_prop.get("status") == "ok" else None, policy),
            "S": _grade(s_prop.get("value") if s_prop.get("status") == "ok" else None, policy),
            "I": _grade(i_prop.get("value") if i_prop.get("status") == "ok" else None, policy),
            "C": ("green" if c_prop.get("admitted") else "red")
                 if c_prop.get("status") == "ok" else "insufficient",
        }
        rows[target] = {"R": r_prop, "S": s_prop, "I": i_prop, "C": c_prop,
                        "flags": flags, "light": _light(flags)}
    return {"workspace": str(workspace), "policy": policy,
            "verifier_modules": verifiers, "targets": rows,
            "target_count": len(rows),
            "ledger": evidence_ledger.summary(workspace)}


def _cli() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="compute the four evidence properties")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    result = report(args.workspace, args.target or None)
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(body + "\n", encoding="utf-8")
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
