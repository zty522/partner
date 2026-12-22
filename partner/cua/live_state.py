"""Bounded in-memory projection for the CUA live console.

This module is a presentation cache only.  It does not execute actions, approve
requests, or replace the durable CuaService/audit store.  Web/API layers may
feed it service projections and planner telemetry; all values are bounded and
JSON serialisable.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from collections import deque
from typing import Any, Mapping

MAX_ACTIONS = 100
MAX_ROUNDS = 100
MAX_TEXT = 400
MAX_FRAME_BYTES = 2 * 1024 * 1024


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    return str(value or "").replace("\x00", "").replace("\n", " ").strip()[:limit]


def _project_action(row: Mapping[str, Any]) -> dict[str, Any]:
    created = float(row.get("created_at") or row.get("timestamp") or 0.0)
    finished = float(row.get("finished_at") or 0.0)
    elapsed = row.get("elapsed_ms")
    if elapsed is None and created and finished:
        elapsed = max(0, int((finished - created) * 1000))
    result = row.get("result") or row.get("error") or ""
    if isinstance(result, Mapping):
        result = result.get("summary") or result.get("message") or result.get("error") or ""
    return {
        "action_id": _text(row.get("action_id"), 160),
        "app": _text(row.get("app"), 80),
        "action": _text(row.get("action") or row.get("verb"), 80),
        "verb": _text(row.get("verb") or row.get("action"), 80),
        "status": _text(row.get("status"), 40),
        "decided_by": _text(row.get("decided_by"), 120),
        "elapsed_ms": max(0, int(elapsed or 0)),
        "result": _text(result),
        "timestamp": finished or created or time.time(),
        "screenshot_url": _text(row.get("screenshot_url"), 500),
        "session_id": _text(row.get("session_id"), 160),
    }


class LiveState:
    """Thread-safe, per-run live projection with latest-frame semantics."""

    def __init__(self, *, max_actions: int = MAX_ACTIONS, max_rounds: int = MAX_ROUNDS) -> None:
        self.max_actions = max(1, min(int(max_actions), MAX_ACTIONS))
        self.max_rounds = max(1, min(int(max_rounds), MAX_ROUNDS))
        self._lock = threading.RLock()
        self._actions: deque[dict[str, Any]] = deque(maxlen=self.max_actions)
        self._rounds: deque[dict[str, Any]] = deque(maxlen=self.max_rounds)
        self._meta: dict[str, Any] = {}
        self._frame: dict[str, Any] | None = None
        self._updated_at = time.time()

    def update_run(self, **fields: Any) -> dict[str, Any]:
        allowed = {"session_id", "job_id", "conversation_id", "model", "engine", "mode", "status"}
        with self._lock:
            for key, value in fields.items():
                if key in allowed:
                    self._meta[key] = _text(value, 200)
            self._touch()
            return self.snapshot()

    def record_action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        projected = _project_action(action)
        with self._lock:
            self._actions.append(projected)
            self._touch()
            return dict(projected)

    def record_planner_round(self, round_no: int, *, command: str = "", elapsed_ms: int = 0,
                             status: str = "") -> dict[str, Any]:
        row = {"round": max(0, int(round_no)), "command": _text(command, MAX_TEXT),
               "elapsed_ms": max(0, int(elapsed_ms)), "status": _text(status, 40),
               "timestamp": time.time()}
        with self._lock:
            self._rounds.append(row)
            self._touch()
            return dict(row)

    def record_frame(self, data: bytes | str, *, source: str = "bridge", at: float | None = None,
                     mime: str = "image/jpeg") -> dict[str, Any]:
        if isinstance(data, str):
            if data.startswith("data:"):
                data_url = data
                encoded = data.split(",", 1)[-1]
            else:
                encoded = data
                data_url = f"data:{mime};base64,{encoded}"
            try:
                raw = base64.b64decode(encoded, validate=True)
            except Exception as exc:
                raise ValueError("frame must be valid base64") from exc
        else:
            raw = bytes(data)
            encoded = base64.b64encode(raw).decode("ascii")
            data_url = f"data:{mime};base64,{encoded}"
        if len(raw) > MAX_FRAME_BYTES:
            raise ValueError("frame exceeds 2 MiB")
        if not (raw.startswith(b"\xff\xd8") or raw.startswith(b"\x89PNG")):
            raise ValueError("frame must be JPEG or PNG")
        frame = {"data_url": data_url, "at": float(at or time.time()),
                 "source": _text(source, 40), "bytes": len(raw)}
        with self._lock:
            self._frame = frame
            self._touch()
            return dict(frame)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            actions = list(self._actions)
            frame = dict(self._frame) if self._frame else None
            return {**self._meta, "status": self._meta.get("status", "idle"),
                    "actions": actions, "recent_actions": actions[-20:],
                    "planner_rounds": list(self._rounds), "frame": frame,
                    "last_frame": frame, "updated_at": self._updated_at}

    def sse_event(self, *, event: str = "state") -> str:
        return f"event: {_text(event, 40) or 'state'}\ndata: {json.dumps(self.snapshot(), ensure_ascii=False)}\n\n"

    def _touch(self) -> None:
        self._updated_at = time.time()


__all__ = ["LiveState", "MAX_ACTIONS", "MAX_ROUNDS", "MAX_FRAME_BYTES"]
