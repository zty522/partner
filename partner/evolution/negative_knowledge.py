"""Negative knowledge for flow candidates (anti reward-hacking / no repeats).

Rejected/inconclusive flow candidates are fingerprinted and stored so future
searches do not spend canary budget on the same bad change.  This is write-only
evidence for the evolution loop; it is not a model-judged verdict.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

NEGATIVE_REL = Path("state") / "evolution" / "negative_knowledge.jsonl"


def flow_fingerprint(document: Dict[str, Any]) -> str:
    nodes = []
    for node in document.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        nodes.append({
            "node_id": str(node.get("node_id") or ""),
            "event_type": str(node.get("event_type") or ""),
            "depends_on": sorted(str(value) for value in node.get("depends_on") or []),
            "parameters": node.get("parameters") or {},
            "optional": bool(node.get("optional")),
            "continue_on_failure": bool(node.get("continue_on_failure")),
        })
    canonical = json.dumps(sorted(nodes, key=lambda row: row["node_id"]),
                           ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def record_outcome(workspace: str | Path, flow_name: str, document: Dict[str, Any],
                   receipt: Dict[str, Any], *, candidate_id: str = "") -> Optional[Dict[str, Any]]:
    decision = str(receipt.get("decision") or "")
    if decision == "promoted":
        return None
    row = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "flow_name": str(flow_name),
        "fingerprint": flow_fingerprint(document),
        "candidate_id": str(candidate_id),
        "decision": decision,
        "quality_mean": receipt.get("candidate_quality_mean"),
        "baseline_seconds": receipt.get("baseline_seconds"),
        "candidate_seconds": receipt.get("candidate_seconds"),
        "scenario_ids": list(receipt.get("scenario_ids") or []),
        "evidence_refs": list(receipt.get("evidence_refs") or [])[:5],
    }
    path = Path(workspace).expanduser() / NEGATIVE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def known_bad(workspace: str | Path, flow_name: str,
              document: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    path = Path(workspace).expanduser() / NEGATIVE_REL
    if not path.is_file():
        return None
    fingerprint = flow_fingerprint(document)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (str(row.get("flow_name") or "") == str(flow_name)
                and str(row.get("fingerprint") or "") == fingerprint):
            return row
    return None


__all__ = ["NEGATIVE_REL", "flow_fingerprint", "known_bad", "record_outcome"]
