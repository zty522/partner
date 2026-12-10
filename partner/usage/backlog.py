"""Candidate backlog: usage signals -> evidence-ranked candidates (G12).

Candidates are derived from redacted signals only; priority is evidence
strength (type weight x frequency + severity), never a manual priority field.
Refresh is cheap and deterministic; ``schedule_refresh`` runs it in a daemon
thread so the foreground turn never waits.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SCHEMA_VERSION = 1
TYPE_WEIGHT = {"job_failed": 5, "correction": 4, "repeat_question": 3,
               "abandoned_turn": 3, "latency_complaint": 2, "follow_up": 1,
               "slow_job": 1}
TITLES = {
    "job_failed": "Job/执行失败：先修根本原因再继续",
    "correction": "用户纠正：把纠正点变成回归用例/提示约束",
    "repeat_question": "重复提问：补上下文/记忆或直接回答",
    "abandoned_turn": "未答复轮次：检查被丢弃/中断的请求",
    "latency_complaint": "时延投诉：定位慢节点并设预算",
    "follow_up": "连续追问：补上下文衔接",
    "slow_job": "慢 Job：核查节点耗时与超时",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _backlog_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / "state" / "usage" / "backlog.json"


def candidates_from_signals(signals: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, Dict[str, Any]] = {}
    for signal in signals or []:
        if not isinstance(signal, dict):
            continue
        kind = str(signal.get("type") or "")
        if kind not in TYPE_WEIGHT:
            continue
        group = groups.setdefault(kind, {"kind": kind, "evidence": [], "severity": [],
                                         "refs": set()})
        evidence = str(signal.get("evidence") or "")
        if evidence and evidence not in group["evidence"]:
            group["evidence"].append(evidence[:300])
        group["severity"].append(int(signal.get("severity") or 1))
        ref = str(signal.get("conversation_id") or signal.get("job_id") or "")
        if ref:
            group["refs"].add(ref)
    candidates: List[Dict[str, Any]] = []
    for kind, group in groups.items():
        frequency = max(1, len(group["evidence"]))
        severity_mean = sum(group["severity"]) / len(group["severity"])
        strength = round(TYPE_WEIGHT[kind] * frequency + severity_mean, 3)
        candidates.append({
            "candidate_id": f"usage_{kind}",
            "kind": kind,
            "title": TITLES.get(kind, kind),
            "status": "open",
            "frequency": frequency,
            "severity_mean": round(severity_mean, 2),
            "evidence_strength": round(TYPE_WEIGHT[kind] * frequency, 3),
            "score": strength,
            "evidence": group["evidence"][:5],
            "source_refs": sorted(group["refs"])[:10],
            "updated_at": _now(),
        })
    candidates.sort(key=lambda row: (-float(row["score"]), str(row["candidate_id"])))
    return candidates


class CandidateBacklog:
    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.path = _backlog_path(self.workspace)

    def load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"schema_version": SCHEMA_VERSION, "updated_at": "", "candidates": []}
        return data if isinstance(data, dict) else {"schema_version": SCHEMA_VERSION,
                                                    "updated_at": "", "candidates": []}

    def save(self, payload: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def refresh(self, signals: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
        if signals is None:
            from partner.usage.read_api import UsageReadAPI

            signals = UsageReadAPI(self.workspace).usage_signals(limit=500)["signals"]
        fresh = candidates_from_signals(signals)
        existing = {str(row.get("candidate_id")): row for row in self.load().get("candidates") or []
                    if isinstance(row, dict)}
        merged: List[Dict[str, Any]] = []
        for row in fresh:
            previous = existing.get(row["candidate_id"]) or {}
            for key in ("status", "notes"):
                if previous.get(key):
                    row[key] = previous[key]
            merged.append(row)
        for candidate_id, previous in existing.items():
            if candidate_id not in {row["candidate_id"] for row in merged}:
                merged.append(previous)
        merged.sort(key=lambda row: (-float(row.get("score") or 0), str(row.get("candidate_id"))))
        payload = {"schema_version": SCHEMA_VERSION, "updated_at": _now(),
                   "signals": int(len(list(signals))) if not isinstance(signals, list) else len(signals),
                   "candidates": merged}
        self.save(payload)
        return {"ok": True, "path": str(self.path), "candidates": len(merged),
                "top": merged[0] if merged else None}

    def set_status(self, candidate_id: str, status: str, *, notes: str = "") -> Dict[str, Any]:
        payload = self.load()
        rows = [row for row in payload.get("candidates") or [] if isinstance(row, dict)]
        found = next((row for row in rows if str(row.get("candidate_id")) == str(candidate_id)), None)
        if found is None:
            raise KeyError(f"candidate not found: {candidate_id}")
        found["status"] = str(status)
        if notes:
            found["notes"] = str(notes)[:1000]
        found["updated_at"] = _now()
        payload["candidates"] = rows
        payload["updated_at"] = _now()
        self.save(payload)
        return {"ok": True, "candidate": found}

    def query(self, *, status: str = "", limit: int = 20, min_score: float = 0.0) -> Dict[str, Any]:
        rows = [row for row in self.load().get("candidates") or []
                if isinstance(row, dict) and float(row.get("score") or 0) >= float(min_score)]
        if status:
            rows = [row for row in rows if str(row.get("status")) == status]
        rows.sort(key=lambda row: (-float(row.get("score") or 0), str(row.get("candidate_id"))))
        limit = max(1, min(int(limit), 100))
        return {"count": len(rows[:limit]), "total": len(rows), "candidates": rows[:limit]}


def schedule_refresh(workspace: str | Path) -> threading.Thread:
    """Non-blocking refresh; a daemon thread means the caller never waits."""

    def _run() -> None:
        try:
            CandidateBacklog(workspace).refresh()
        except Exception:  # noqa: BLE001 - background refresh must not crash callers
            pass

    thread = threading.Thread(target=_run, name="usage-backlog-refresh", daemon=True)
    thread.start()
    return thread


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Usage candidate backlog")
    parser.add_argument("--workspace", default="")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    if not args.workspace:
        raise SystemExit("--workspace is required")
    backlog = CandidateBacklog(args.workspace)
    if args.refresh:
        print(json.dumps(backlog.refresh(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(backlog.query(limit=args.limit), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
