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


def collect_proposal_evidence(repo_root: str | Path, workspace: str | Path,
                              flow_name: str) -> Dict[str, Any]:
    """Run-log latency + deterministic benchmark + usage backlog + knowledge refs."""

    repo = Path(repo_root).expanduser()
    ws = Path(workspace).expanduser()
    evidence = node_latency_profile(ws, flow_name)
    benchmark: Dict[str, Any] = {}
    report_path = repo / "benchmark" / ".report" / "report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
        benchmark = {"path": str(report_path),
                     "pass_rate": summary.get("pass_rate"),
                     "total": summary.get("total"),
                     "regressions": summary.get("regressions") or []}
    except (OSError, ValueError):
        benchmark = {}
    usage: List[Dict[str, Any]] = []
    try:
        backlog = json.loads((ws / "state" / "usage" / "backlog.json").read_text(encoding="utf-8"))
        for row in (backlog.get("candidates") or [])[:5]:
            if isinstance(row, dict):
                usage.append({"candidate_id": row.get("candidate_id"),
                              "kind": row.get("kind"), "score": row.get("score")})
    except (OSError, ValueError):
        usage = []
    knowledge: List[Dict[str, Any]] = []
    for index_path in (repo / "docs" / "rsi" / "knowledge" / "index.json",
                       ws / "state" / "active_learning" / "index.json"):
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows[:5]:
            if isinstance(row, dict):
                knowledge.append({"source": str(index_path),
                                  "id": row.get("id") or row.get("candidate_id"),
                                  "title": row.get("title"),
                                  "tags": row.get("tags") or []})
    evidence["benchmark"] = benchmark
    evidence["usage_backlog"] = usage
    evidence["knowledge_refs"] = knowledge
    return evidence


def _apply_operations(nodes: List[Dict[str, Any]], operations: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    result = [dict(node) for node in nodes]
    by_id = {str(node.get("node_id")): node for node in result}
    for operation in operations:
        if not isinstance(operation, dict):
            continue
        op = str(operation.get("op") or "")
        node_id = str(operation.get("node_id") or "")
        if op == "remove_node":
            if node_id not in by_id:
                raise ValueError(f"remove_node: unknown node {node_id!r}")
            removed = by_id.pop(node_id)
            result = [node for node in result if str(node.get("node_id")) != node_id]
            deps = [str(value) for value in removed.get("depends_on") or []]
            for node in result:
                depends = [str(value) for value in node.get("depends_on") or []]
                if node_id in depends:
                    replaced: List[str] = []
                    for value in depends:
                        if value != node_id:
                            replaced.append(value)
                            continue
                        for dep in deps:
                            if dep not in replaced:
                                replaced.append(dep)
                    node["depends_on"] = replaced
        elif op == "add_node":
            node = operation.get("node")
            if not isinstance(node, dict) or not node.get("node_id") or not node.get("event_type"):
                raise ValueError("add_node: node needs node_id/event_type")
            nid = str(node["node_id"])
            if nid in by_id:
                raise ValueError(f"add_node: duplicate node {nid!r}")
            new_node = dict(node)
            new_node["depends_on"] = [str(value) for value in new_node.get("depends_on") or []]
            result.append(new_node)
            by_id[nid] = new_node
        elif op == "set_depends_on":
            node = by_id.get(node_id)
            if node is None:
                raise ValueError(f"set_depends_on: unknown node {node_id!r}")
            node["depends_on"] = [str(value) for value in operation.get("depends_on") or []]
        elif op == "set_parameters":
            node = by_id.get(node_id)
            if node is None:
                raise ValueError(f"set_parameters: unknown node {node_id!r}")
            parameters = operation.get("parameters")
            node["parameters"] = dict(parameters) if isinstance(parameters, dict) else {}
        elif op == "set_event_type":
            node = by_id.get(node_id)
            if node is None:
                raise ValueError(f"set_event_type: unknown node {node_id!r}")
            node["event_type"] = str(operation.get("event_type") or "")
        elif op == "set_continue_on_failure":
            node = by_id.get(node_id)
            if node is None:
                raise ValueError(f"set_continue_on_failure: unknown node {node_id!r}")
            node["continue_on_failure"] = bool(operation.get("continue_on_failure"))
        else:
            raise ValueError(f"unknown flow operation: {op!r}")
    return result


def propose_flow_with_operations(repo_root: str | Path, flow_name: str,
                                 operations: Iterable[Dict[str, Any]], *,
                                 evidence: Dict[str, Any] | None = None,
                                 rationale: str = "") -> Dict[str, Any]:
    """Apply a caller-supplied multi-operation flow edit and return a candidate."""

    from partner.evolution.flow_candidate import validate_flow_candidate

    document = _active_document(flow_name)
    nodes = _apply_operations([dict(node) for node in document.get("nodes") or []], operations)
    new_document = dict(document)
    new_document["nodes"] = nodes
    new_document["version"] = _bump_minor(document.get("version") or "1.0.0")
    validation = validate_flow_candidate(repo_root, new_document)
    if not validation.get("ok"):
        raise ValueError("flow operations produce an invalid candidate: "
                         + "; ".join(validation.get("problems") or [])[:500])
    return {
        "ok": True,
        "flow_name": flow_name,
        "from_version": str(document.get("version") or ""),
        "to_version": new_document["version"],
        "operations": list(operations),
        "flow_document": new_document,
        "evidence": dict(evidence or {}),
        "change": "operations: " + ", ".join(str(op.get("op")) for op in operations if isinstance(op, dict)),
        "hypothesis": rationale or "multi-operation flow edit proposed from evidence",
        "expected_improvement": "validated by behavioural canary; latency is a secondary criterion",
        "risk": "multi-node edits can change orchestration semantics; canary + promotion gate + rollback required",
        "rollback": f"git revert the flow-apply commit; active flow returns to {document.get('version')}",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def propose_for_flow(repo_root: str | Path, workspace: str | Path, flow_name: str,
                     *, node_id: str = "", rationale: str = "") -> Dict[str, Any]:
    evidence = collect_proposal_evidence(repo_root, workspace, flow_name)
    benchmark = evidence.get("benchmark") or {}
    try:
        benchmark_pass_rate = float(benchmark.get("pass_rate") or 0.0)
    except (TypeError, ValueError):
        benchmark_pass_rate = 0.0
    if benchmark and (benchmark.get("regressions") or benchmark_pass_rate < 1.0):
        return {"ok": False,
                "reason": "benchmark regressions present; a latency-only flow change is unsafe",
                "flow_name": flow_name, "evidence": evidence,
                "decision_factors": {"benchmark_ok": False,
                                     "benchmark_pass_rate": benchmark_pass_rate}}
    usage = evidence.get("usage_backlog") or []
    latency_demand = any(str(row.get("kind") or "") in {"latency_complaint", "slow_job"}
                         for row in usage if isinstance(row, dict))
    knowledge = evidence.get("knowledge_refs") or []
    proposal = propose_flow_from_evidence(repo_root, flow_name, evidence=evidence,
                                          node_id=node_id, rationale=rationale)
    proposal["evidence"]["benchmark"] = benchmark
    proposal["evidence"]["usage_backlog"] = usage
    proposal["evidence"]["knowledge_refs"] = knowledge
    proposal["decision_factors"] = {
        "benchmark_ok": True,
        "latency_demand_from_usage": latency_demand,
        "knowledge_refs": [row.get("id") for row in knowledge][:5],
        "basis": ("run-log node latency" if not latency_demand
                  else "run-log node latency + usage latency signals"),
    }
    if latency_demand:
        proposal["hypothesis"] = (str(proposal.get("hypothesis") or "")
                                  + "（usage backlog 含 latency/slow_job 信号，支持该延迟优化）")
    return proposal


__all__ = ["collect_proposal_evidence", "node_latency_profile",
           "propose_flow_from_evidence", "propose_flow_with_operations",
           "propose_for_flow"]
