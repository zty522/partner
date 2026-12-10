"""Evidence-driven Event Flow proposals (data-only candidates).

A flow proposal is built from observed node latency/failure evidence, not from a
model's free-form rewrite: pick one bounded change (currently: drop one
identified node and rewire its dependents), bump the version, and let the
behavioural canary decide whether it is a real improvement.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

REMOVABLE_NODE_PREFIXES = ("presentation.", "notes.", "memory.", "commitment.",
                           "cycle.", "evolution.", "core.", "supervise.")
REQUIRED_NODE_IDS = {"send", "delivery_verify"}


def node_latency_profile(workspace: str | Path, flow_type: str, *,
                         limit_jobs: int = 50) -> Dict[str, Any]:
    """Aggregate finished-event durations per node for one flow type."""

    root = Path(workspace).expanduser() / "state" / "run_logs"
    jobs: List[Path] = []
    if root.is_dir():
        jobs = sorted((path for path in root.iterdir() if path.is_dir()),
                      key=lambda path: path.stat().st_mtime, reverse=True)[:max(1, int(limit_jobs))]
    totals: Dict[str, float] = {}
    counts: Dict[str, int] = {}
    samples: List[str] = []
    for job in jobs:
        events_path = job / "events.jsonl"
        if not events_path.is_file():
            continue
        try:
            lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        used = False
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if str(event.get("flow_type") or "") != str(flow_type):
                continue
            if str(event.get("phase") or "") != "finished":
                continue
            duration = float(event.get("duration_ms") or 0.0) / 1000.0
            node = str(event.get("node_id") or "")
            if not node or duration <= 0:
                continue
            totals[node] = totals.get(node, 0.0) + duration
            counts[node] = counts.get(node, 0) + 1
            used = True
        if used:
            samples.append(str(job))
    profile = {node: {"avg_seconds": round(totals[node] / counts[node], 3),
                      "total_seconds": round(totals[node], 3),
                      "samples": counts[node]}
               for node in sorted(totals, key=lambda name: -totals[name] / counts[name])}
    return {"flow_type": flow_type, "jobs": samples, "nodes": profile,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _bump_minor(version: str) -> str:
    parts = str(version or "1.0.0").split(".")
    while len(parts) < 3:
        parts.append("0")
    return f"{int(parts[0])}.{int(parts[1]) + 1}.0"


def _active_document(flow_name: str) -> Dict[str, Any]:
    from partner.event_fabric.flows import definition_to_dict
    from partner.kernel.ports import flow_definitions

    active, _versions = flow_definitions()
    definition = active.get(flow_name)
    if definition is None:
        raise KeyError(f"unknown active flow: {flow_name}")
    return definition_to_dict(definition)


def propose_flow_from_evidence(repo_root: str | Path, flow_name: str, *,
                               evidence: Dict[str, Any],
                               node_id: str = "",
                               rationale: str = "") -> Dict[str, Any]:
    """Drop one high-latency node and rewire dependents; return a flow candidate."""

    document = _active_document(flow_name)
    nodes = [dict(node) for node in document.get("nodes") or []]
    profile = (evidence.get("nodes") if isinstance(evidence.get("nodes"), dict) else {})
    if node_id:
        target = next((row for row in nodes if str(row.get("node_id")) == node_id), None)
        if target is None:
            raise ValueError(f"node not found in {flow_name}: {node_id}")
    else:
        candidates = []
        for row in nodes:
            node = str(row.get("node_id") or "")
            event_type = str(row.get("event_type") or "")
            if node in REQUIRED_NODE_IDS or node.startswith("delivery."):
                continue
            if not event_type.startswith(REMOVABLE_NODE_PREFIXES):
                continue
            stats = profile.get(node) if isinstance(profile.get(node), dict) else {}
            candidates.append((float(stats.get("avg_seconds") or 0.0), node))
        if not candidates:
            raise ValueError(f"no removable node found for {flow_name}")
        candidates.sort(reverse=True)
        node_id = candidates[0][1]
        target = next(row for row in nodes if str(row.get("node_id")) == node_id)
    deps = [str(value) for value in target.get("depends_on") or []]
    merged = [row for row in nodes if str(row.get("node_id")) != node_id]
    for row in merged:
        depends = [str(value) for value in row.get("depends_on") or []]
        if node_id in depends:
            replaced: List[str] = []
            for value in depends:
                if value != node_id:
                    replaced.append(value)
                    continue
                for dep in deps:
                    if dep not in replaced:
                        replaced.append(dep)
            row["depends_on"] = replaced
    new_document = dict(document)
    new_document["version"] = _bump_minor(document.get("version") or "1.0.0")
    new_document["nodes"] = merged
    stats = profile.get(node_id) if isinstance(profile.get(node_id), dict) else {}
    proposal = {
        "ok": True,
        "flow_name": flow_name,
        "from_version": str(document.get("version") or ""),
        "to_version": new_document["version"],
        "removed_nodes": [node_id],
        "rewired": {node_id: deps},
        "flow_document": new_document,
        "evidence": {"node_latency": stats, "profile_jobs": evidence.get("jobs") or []},
        "change": f"remove {node_id} from {flow_name} and rewire dependents",
        "hypothesis": (rationale or
                       f"{node_id} is the highest-latency removable node; dropping it should "
                       "reduce turn latency without changing the delivery/quality path"),
        "expected_improvement": (f"remove ~{stats.get('avg_seconds', 0)}s per turn from {flow_name}"),
        "risk": "if the node carried quality/verification responsibility, the canary's "
                "held-out scenarios must still pass; otherwise reject and rollback",
        "rollback": f"git revert the flow-apply commit; active flow returns to {document.get('version')}",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    return proposal


def propose_for_flow(repo_root: str | Path, workspace: str | Path, flow_name: str,
                     *, node_id: str = "", rationale: str = "") -> Dict[str, Any]:
    evidence = node_latency_profile(workspace, flow_name)
    return propose_flow_from_evidence(repo_root, flow_name, evidence=evidence,
                                      node_id=node_id, rationale=rationale)


__all__ = ["node_latency_profile", "propose_flow_from_evidence", "propose_for_flow"]
