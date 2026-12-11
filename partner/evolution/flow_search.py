"""Multi-candidate canary search: evaluate N flow candidates, rank, select/reject.

Quality comes first: only candidates whose canary decision is `promoted` (all
scenario files/messages/quality checks pass, no quality regression, no slowdown)
are eligible; among them rank by quality score, then speedup, then absolute
runtime.  A single baseline is reused across candidates to cut canary cost.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.evolution.flow_canary import evaluate_flow_candidate
from partner.evolution.negative_knowledge import known_bad, record_outcome

SEARCH_STATE_REL = Path("state") / "evolution" / "search"
MAX_SEARCH_CANDIDATES = 4
MAX_SEARCH_ATTEMPTS = 3


def _rank_key(row: Dict[str, Any]) -> tuple:
    receipt = row.get("receipt") or {}
    promoted = 1 if (receipt.get("ok") and receipt.get("decision") == "promoted") else 0
    quality = float(receipt.get("candidate_quality_mean") or 0.0)
    speedup = float(receipt.get("speedup_ratio") or 0.0)
    seconds = float(receipt.get("candidate_seconds") or 10 ** 9)
    return (promoted, quality, speedup, -seconds)


def evaluate_flow_candidates(repo_root: str | Path, documents: List[Dict[str, Any]], *,
                             scenario_ids: Optional[List[str]] = None,
                             workspace_root: str | Path,
                             config_source: str | Path | None = None,
                             timeout_seconds: float = 600.0,
                             attempts: int = 1,
                             runner=None) -> Dict[str, Any]:
    """Evaluate candidates sequentially with one shared baseline; rank quality-first."""

    root = Path(repo_root).expanduser().resolve()
    ws = Path(workspace_root).expanduser().resolve()
    search_id = f"search_{uuid.uuid4().hex[:12]}"
    out_dir = ws / SEARCH_STATE_REL / search_id
    out_dir.mkdir(parents=True, exist_ok=True)
    documents = [doc for doc in documents if isinstance(doc, dict)]
    if len(documents) > MAX_SEARCH_CANDIDATES:
        receipt = {"ok": False, "decision": "rejected",
                   "reason": f"search budget: at most {MAX_SEARCH_CANDIDATES} candidates",
                   "search_id": search_id, "candidates": []}
        (out_dir / "search.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
        return receipt
    if int(attempts) > MAX_SEARCH_ATTEMPTS:
        receipt = {"ok": False, "decision": "rejected",
                   "reason": f"search budget: at most {MAX_SEARCH_ATTEMPTS} attempts",
                   "search_id": search_id, "candidates": []}
        (out_dir / "search.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
        return receipt
    if not documents:
        receipt = {"ok": False, "decision": "rejected", "reason": "no candidate documents",
                   "search_id": search_id, "candidates": []}
        (out_dir / "search.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
        return receipt
    baseline_receipt: Optional[Dict[str, Any]] = None
    rows: List[Dict[str, Any]] = []
    for index, document in enumerate(documents):
        candidate_id = str(document.get("name") or f"candidate_{index}")
        flow_name = str(document.get("name") or "")
        bad = known_bad(ws, flow_name, document)
        if bad:
            rows.append({"index": index, "candidate_id": candidate_id,
                         "decision": "rejected", "ok": False,
                         "quality_mean": bad.get("quality_mean"),
                         "speedup_ratio": None, "candidate_seconds": None,
                         "baseline_seconds": bad.get("baseline_seconds"),
                         "quality_regressed": None,
                         "known_bad": True, "skip_reason": "known bad candidate",
                         "receipt": {"ok": False, "decision": "rejected",
                                     "reason": "known bad candidate (negative knowledge)"}})
            continue
        receipt = evaluate_flow_candidate(
            root, document,
            scenario_ids=scenario_ids or None,
            workspace_root=ws,
            config_source=config_source,
            timeout_seconds=timeout_seconds,
            attempts=attempts,
            runner=runner,
            baseline_receipt=baseline_receipt,
        )
        record_outcome(ws, flow_name, document, receipt, candidate_id=candidate_id)
        rows.append({"index": index, "candidate_id": candidate_id,
                     "decision": receipt.get("decision"),
                     "ok": bool(receipt.get("ok")),
                     "quality_mean": receipt.get("candidate_quality_mean"),
                     "speedup_ratio": receipt.get("speedup_ratio"),
                     "candidate_seconds": receipt.get("candidate_seconds"),
                     "baseline_seconds": receipt.get("baseline_seconds"),
                     "quality_regressed": receipt.get("quality_regressed"),
                     "receipt": receipt})
        if baseline_receipt is None and receipt.get("scenarios"):
            baseline_receipt = receipt
    ranked = sorted(rows, key=_rank_key, reverse=True)
    selected = ranked[0] if ranked else None
    promoted_rows = [row for row in rows if _rank_key(row)[0] == 1]
    decision = "promoted" if promoted_rows else (
        "rejected" if all(not row.get("ok") for row in rows) else "inconclusive")
    receipt = {
        "ok": bool(promoted_rows),
        "decision": decision,
        "search_id": search_id,
        "selected_index": selected.get("index") if selected else None,
        "ranking": [{key: row.get(key) for key in (
            "index", "candidate_id", "decision", "ok", "quality_mean",
            "speedup_ratio", "candidate_seconds", "quality_regressed")} for row in ranked],
        "candidates": [{key: row.get(key) for key in (
            "index", "candidate_id", "decision", "ok", "quality_mean",
            "speedup_ratio", "candidate_seconds", "baseline_seconds",
            "quality_regressed", "known_bad")} for row in rows],
        "evidence_refs": [str(out_dir / "search.json")],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (out_dir / "search.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
    return receipt


__all__ = ["MAX_SEARCH_ATTEMPTS", "MAX_SEARCH_CANDIDATES", "SEARCH_STATE_REL",
           "evaluate_flow_candidates"]
