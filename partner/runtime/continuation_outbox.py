"""Durable outbox for continuation Jobs projected into the web conversation.

Runtime writes a small row when a continuation Job reaches terminal; the web
read path projects it into the parent conversation.  This keeps the executor
independent of the web layer (no upward import/cycle) and preserves append-only
conversation storage.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

OUTBOX_REL = Path("state") / "evolution" / "continuation_outbox.jsonl"
MAX_ROWS = 2000


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / OUTBOX_REL


def record(workspace: str | Path, conversation_id: str, job_id: str,
           round_number: int = 0) -> Dict[str, Any]:
    conversation_id = str(conversation_id or "").strip()
    job_id = str(job_id or "").strip()
    if not conversation_id or not job_id:
        return {"ok": False, "reason": "conversation/job id required"}
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "conversation_id": conversation_id, "job_id": job_id,
           "round": int(round_number or 0)}
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "row": row}


def rows(workspace: str | Path, conversation_id: str = "",
         limit: int = 200) -> List[Dict[str, Any]]:
    path = _path(workspace)
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines[-MAX_ROWS:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if conversation_id and str(row.get("conversation_id") or "") != str(conversation_id):
            continue
        out.append(row)
    return out[-max(1, int(limit)):]


__all__ = ["MAX_ROWS", "OUTBOX_REL", "record", "rows"]
