"""Critic calibration ledger (Meta-Rewarding, EMNLP 2025 main).

Meta-Rewarding trains a meta-judge to evaluate the judge's own judgements so the
judge's standards improve instead of saturating or reward-hacking.  Here the
"judge" is the LLM `candidate_critic`; the "meta-feedback" is the later,
deterministic outcome of the same candidate (isolate / promote / reject).

This module is a small, deterministic, LLM-free ledger:
  - `record`    appends one critic verdict (accepted / problems / source).
  - `outcome`   back-fills the deterministic result for a candidate_id.
  - `summary`   renders a calibration hint injected into future critic prompts.
  - `consistency` returns (consistent_count, closed_count) for tests.

The verdict is never promotion evidence; it only gates entry into isolation.
"""
from __future__ import annotations

import json
import os
from typing import Any

_LEDGER_REL = os.path.join("state", "application", "calibration", "critic_calibration.json")
_OK_OUTCOMES = {"isolate_ok", "promoted"}
_BAD_OUTCOMES = {"isolate_failed", "rejected"}


def _ledger_path(workspace: str) -> str:
    if not workspace:
        workspace = os.path.join(os.path.expanduser("~"), ".partner_scratch")
    return os.path.join(workspace, _LEDGER_REL)


def _load(workspace: str) -> list[dict[str, Any]]:
    p = _ledger_path(workspace)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as fh:
            rows = json.load(fh)
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(workspace: str, rows: list[dict[str, Any]]) -> None:
    p = _ledger_path(workspace)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)


def record(workspace: str, candidate_id: str, accepted: bool,
           problems: str = "", source: str = "candidate_critic") -> dict[str, Any]:
    """Append one critic verdict.  Returns the row dict."""
    rows = _load(workspace)
    row = {
        "ts": _now_iso(),
        "candidate_id": str(candidate_id or ""),
        "accepted": bool(accepted),
        "problems": str(problems or ""),
        "source": str(source or "candidate_critic"),
        "outcome": None,
    }
    rows.append(row)
    _save(workspace, rows)
    return row


def outcome(workspace: str, candidate_id: str, result: str) -> bool:
    """Back-fill the deterministic outcome for the most recent open verdict.

    `result` should be one of isolate_ok / isolate_failed / promoted / rejected.
    Returns True if a row was updated.
    """
    rows = _load(workspace)
    updated = False
    for row in reversed(rows):
        if row.get("candidate_id") == str(candidate_id or "") and row.get("outcome") is None:
            row["outcome"] = str(result)
            updated = True
            break
    if updated:
        _save(workspace, rows)
    return updated


def _consistent(row: dict[str, Any]) -> bool:
    accepted = bool(row.get("accepted"))
    out = str(row.get("outcome") or "")
    if accepted:
        return out in _OK_OUTCOMES
    return out in _BAD_OUTCOMES


def consistency(workspace: str, window: int = 200) -> tuple[int, int]:
    """Return (consistent_count, closed_count) over the last `window` rows."""
    rows = _load(workspace)[-window:]
    closed = [r for r in rows if r.get("outcome")]
    ok = sum(1 for r in closed if _consistent(r))
    return ok, len(closed)


def summary(workspace: str, window: int = 8) -> str:
    """Render a calibration hint for injection into the critic prompt.

    Empty string when there is no history yet (prompt unchanged).
    """
    rows = _load(workspace)[-window:]
    if not rows:
        return ""
    n = len(rows)
    accepted = sum(1 for r in rows if r.get("accepted"))
    closed = [r for r in rows if r.get("outcome")]
    parts = ["最近 %d 次 critic 判决：accepted=%d/%d" % (n, accepted, n)]
    if closed:
        ok = sum(1 for r in closed if _consistent(r))
        parts.append("已按 isolate/promote 结果回填 %d 条，判决与结果一致 %d/%d" % (len(closed), ok, len(closed)))
        if ok < len(closed):
            parts.append("存在判决与事后结果不一致：请校准评判标准（accepted 仅代表可进入隔离试验，最终以 isolate/promote 结果为准），不要因历史误判而循环放宽或收紧")
        elif accepted > max(1, n // 2):
            parts.append("accepted 比例偏高：注意防止 reward hacking，accepted 不等于修复成立")
    else:
        parts.append("尚无回填结果：请以 isolate/promote 实际结果校准，勿把 accepted 当作生产晋升")
    return "；".join(parts)


def _now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
