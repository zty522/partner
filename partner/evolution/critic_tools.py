"""CRITIC-style tool-interactive validation (ICLR 2024, arXiv 2305.11738).

CRITIC lets an LLM validate its own output with external tools and revise it
based on the tool feedback (validate -> revise loop), instead of trusting the
black-box generation.

Here the "tool" is the deterministic business artifact (e.g. grouped_metrics.json
produced by a real execute).  Numeric claims inside synthesized findings are
cross-checked against the artifact values; mismatches are returned so the
caller can inject a revision instruction.

Deterministic and LLM-free.
"""
from __future__ import annotations

import re
from typing import Any

_METRIC_PATTERN = re.compile(
    r"(?P<name>(?:\d[\d\-+]*\s*)?(?:[一-龥]{1,12}\s*)?[A-Za-z_][A-Za-z0-9_\-]{1,32}|[一-龥]{2,12})"
    r"\s*(?:[=:：]|[为是达约至])?\s*(?P<sign>[+-]?)(?P<value>\d+(?:\.\d+)?)\s*(?P<pct>%|%)?"
)


def extract_metrics(text: str) -> list[tuple[str, float]]:
    """Extract (metric_name, numeric_value) pairs from claim text.

    Example: "MAE 7.645；bias=-12.71；误差率 8.3%" ->
    [("mae", 7.645), ("bias", -12.71), ("误差率", 8.3)].
    """
    out: list[tuple[str, float]] = []
    for m in _METRIC_PATTERN.finditer(str(text or "")):
        name = (m.group("name") or "").strip()
        sign = -1.0 if m.group("sign") == "-" else 1.0
        try:
            value = sign * float(m.group("value"))
        except (TypeError, ValueError):
            continue
        if not name or abs(value) > 1e12:
            continue
        out.append((name, value))
    return out


def _normalize(name: str) -> str:
    n = str(name or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    return re.sub(r"[一-龥]+", "", n)


def _match_ground_key(claim_key: str, ground: dict[str, float]) -> str | None:
    """Exact match first, then digit-prefix-stripped key ('4160mae' -> 'mae'),
    then substring containment ('mae' -> 'maecorrected')."""
    if claim_key in ground:
        return claim_key
    stripped = re.sub(r"^\d+", "", claim_key)
    if stripped and stripped != claim_key and stripped in ground:
        return stripped
    for kk in dict.fromkeys([claim_key, stripped]):
        if not kk or len(kk) < 3:
            continue
        candidates = [k for k in ground
                      if (kk in k and len(k) - len(kk) <= 20)
                      or (k in kk and len(kk) - len(k) <= 20)]
        if candidates:
            return min(candidates, key=len)
    return None


def tool_validate(text: str, artifact_values: dict[str, Any]) -> list[dict[str, Any]]:
    """Cross-check numeric claims against known artifact values.

    Returns mismatches: [{claim_name, claim_value, artifact_value}] where the
    absolute difference exceeds 1e-6.  Unknown metric names are ignored (the
    tool can only validate what it has ground truth for).
    """
    ground = {_normalize(k): float(v) for k, v in (artifact_values or {}).items()
              if isinstance(v, (int, float))}
    mismatches: list[dict[str, Any]] = []
    for name, value in extract_metrics(text):
        key = _normalize(name)
        gk = _match_ground_key(key, ground)
        if gk is None:
            continue
        gv = ground[gk]
        if abs(value - gv) > 1e-6:
            mismatches.append({"claim_name": name, "claim_value": value,
                               "artifact_value": gv})
    return mismatches


def revise_prompt(text: str, mismatches: list[dict[str, Any]]) -> str:
    """CRITIC revision instruction fed back into the LLM."""
    if not mismatches:
        return ""
    items = "；".join(
        "{} 论断={} 与真实产物={} 不一致".format(
            m.get("claim_name"), m.get("claim_value"), m.get("artifact_value"))
        for m in mismatches[:8])
    return ("；CRITIC 工具校验发现 {} 处与真实业务产物不一致：{}。"
            "请按真实产物数值修订对应论断，禁止保留冲突数字。").format(len(mismatches), items)


def collect_artifact_values(params: dict[str, Any]) -> dict[str, Any]:
    """Gather numeric ground truth from flow_outputs semantic_output (execute /
    read / verify nodes) so claims can be validated against real artifacts."""
    values: dict[str, Any] = {}
    flow = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for node in flow.values():
        if not isinstance(node, dict):
            continue
        sem = node.get("semantic_output")
        if isinstance(sem, dict):
            for k, v in sem.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    values[str(k)] = v
        summary = node.get("summary")
        if isinstance(summary, str):
            for name, value in extract_metrics(summary):
                values.setdefault(_normalize(name) + "_from_summary", value)
    return values
