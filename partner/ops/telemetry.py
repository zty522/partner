"""Local-only telemetry events with redaction and bounded fields (G11)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

from .credentials import redact_mapping

MAX_FIELD_CHARS = 2000


def emit(event: str, payload: Dict[str, Any] | None = None, *,
         workspace: str | Path, max_events_bytes: int = 5_000_000) -> Dict[str, Any]:
    directory = Path(workspace).expanduser() / "state" / "telemetry"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "events.jsonl"
    safe_payload = redact_mapping({str(k): (str(v)[:MAX_FIELD_CHARS] if isinstance(v, str) else v)
                                   for k, v in (payload or {}).items()})
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": str(event)[:120],
           "payload": safe_payload}
    try:
        if path.is_file() and path.stat().st_size > max_events_bytes:
            rotated = directory / "events.1.jsonl"
            try:
                if rotated.is_file():
                    rotated.unlink()
                path.rename(rotated)
            except OSError:
                pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return {"ok": False, "event": event, "path": str(path)}
    return {"ok": True, "event": event, "path": str(path)}


def scan_secrets(paths) -> list[dict[str, str]]:
    from .credentials import assert_clean

    findings: list[dict[str, str]] = []
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        ok, reason = assert_clean(text)
        if not ok:
            findings.append({"path": str(path), "reason": reason})
    return findings


__all__ = ["emit", "scan_secrets"]
