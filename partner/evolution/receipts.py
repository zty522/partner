"""Deterministic user-facing summary for one self-evolution job.

User-visible notifications and bubbles must be generated from execution
receipts (apply_source / decision / release_compare / runtime_verify / record),
not from model narrative.  Three states are possible:

* ``applied``      – production_effective is true (only then may we say 已落地)
* ``no_attempt``   – no candidate reached isolation/apply at all
* ``inconclusive`` – a candidate was attempted but not verified/applied

Anything missing is treated conservatively as ``no_attempt``/``inconclusive``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def evolution_dir(workspace: str | Path, job_id: str) -> Path:
    return Path(workspace).expanduser() / "state" / "cycles" / str(job_id) / "evolution"


def load_evolution_receipt(workspace: str | Path, job_id: str) -> dict[str, Any]:
    base = evolution_dir(workspace, job_id)
    apply = _read(base / "apply_source.json")
    decision = _read(base / "decision.json")
    release = _read(base / "release_compare.json")
    record = _read(base / "record.json")
    runtime_verify = _read(base / "runtime_verify.json")
    rollback = _read(base / "rollback.json")
    selected = decision.get("selected_attempt") or release.get("selected_attempt")
    attempts = []
    for path in sorted(base.glob("isolate_*.json")):
        row = _read(path)
        attempts.append({"name": path.stem, "ready": bool(row.get("ready")),
                         "reason": str(row.get("reason") or "")})
    pair_runs = 0
    for path in sorted(base.glob("baseline_*.json")):
        row = _read(path)
        pair_runs += 1 if row.get("executed") else 0
    for path in sorted(base.glob("candidate_run_*.json")):
        row = _read(path)
        pair_runs += 1 if row.get("executed") else 0
    files = [str(value) for value in (apply.get("files") or []) if str(value)]
    production = bool(
        apply.get("production_effective") is True
        or record.get("production_effective") is True
        or decision.get("production_effective") is True
    )
    if production and rollback.get("status") in {"rolled_back", "verified", "mismatch"}:
        production = False
    if production:
        state = "applied"
    elif (not selected or apply.get("status") in {"no_attempt", "isolate_unavailable", "dry_run_failed"}
          or (not any(row["ready"] for row in attempts) and pair_runs == 0)):
        state = "no_attempt"
    else:
        state = "inconclusive"
    reason = str(
        apply.get("reason") or decision.get("reason") or release.get("reason")
        or record.get("reason") or ""
    ).strip()
    return {
        "state": state,
        "production_effective": production,
        "applied": state == "applied",
        "apply_status": str(apply.get("status") or ""),
        "decision": str(decision.get("decision") or record.get("decision", {}).get("decision") or ""),
        "selected_attempt": selected,
        "attempt_count": len(attempts) or int(record.get("attempt_count") or 0),
        "isolatable_attempts": sum(1 for row in attempts if row["ready"]),
        "pair_runs": pair_runs,
        "files": files,
        "runtime_verify_status": str(runtime_verify.get("status") or ""),
        "rollback_status": str(rollback.get("status") or ""),
        "reason": reason[:300],
    }


def _file_list(files: list[str], limit: int = 3) -> str:
    names = [Path(path).name for path in files[:limit]]
    return "、".join(names) + (" 等" if len(files) > limit else "")


def summary_from_receipt(receipt: dict[str, Any]) -> str:
    """Build a conservative user-facing summary from receipt facts."""

    state = str(receipt.get("state") or "inconclusive")
    if state == "applied" and receipt.get("production_effective"):
        files = _file_list(list(receipt.get("files") or []))
        suffix = f"（{files}）" if files else ""
        return f"本轮自进化已落地{suffix}：改动已通过验证并生效。"
    if state == "no_attempt":
        detail = "没有候选通过隔离验证" if receipt.get("pair_runs") == 0 else "没有可应用的候选"
        return f"本轮自进化未形成可落地改动：{detail}；源码未修改。"
    decision = str(receipt.get("decision") or "inconclusive")
    return (f"本轮自进化未落地：候选未通过验证或未应用（结果：{decision}）；"
            "源码未修改。")


def is_applied(receipt: dict[str, Any]) -> bool:
    return bool(receipt.get("state") == "applied" and receipt.get("production_effective") is True)


__all__ = ["evolution_dir", "load_evolution_receipt", "summary_from_receipt", "is_applied"]
