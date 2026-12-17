"""Privacy / telemetry switch (2026-12-17).  Telemetry is OFF by default; no network calls.

Complements the existing local-only ``ops.telemetry.emit`` event writer:
this module owns the explicit user-facing privacy settings and only records
local events when the user opted in.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

DEFAULT = {"telemetry": False, "include_message_text": False, "crash_reports": False}


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / "config" / "privacy.json"


def privacy_status(workspace: str | Path) -> dict[str, Any]:
    path = _path(workspace)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        raw = {}
    value = dict(DEFAULT)
    if isinstance(raw, dict):
        for key in DEFAULT:
            if key in raw:
                value[key] = bool(raw[key])
    value["config_path"] = str(path)
    value["network_upload"] = False  # this build never uploads telemetry
    return value


def update_privacy(workspace: str | Path, **changes: Any) -> dict[str, Any]:
    current = privacy_status(workspace)
    current.pop("config_path", None)
    current.pop("network_upload", None)
    for key in DEFAULT:
        if key in changes:
            current[key] = bool(changes[key])
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return privacy_status(workspace)


def record_local_event(workspace: str | Path, event: str, **fields: Any) -> dict[str, Any] | None:
    """Persist a local-only diagnostic event only when telemetry is enabled."""
    status = privacy_status(workspace)
    if not status.get("telemetry"):
        return None
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": str(event)}
    for key, value in fields.items():
        if key in {"message", "text", "prompt"} and not status.get("include_message_text"):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            row[str(key)] = value
        else:
            row[str(key)] = str(value)[:300]
    path = Path(workspace).expanduser() / "state" / "telemetry" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


__all__ = ["DEFAULT", "privacy_status", "update_privacy", "record_local_event"]
