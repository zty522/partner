"""Where the backend actually runs — one live source for the console.

The web UI must never hardcode "本机管理员" or "服务正常": the same build runs
on a laptop and on a server.  This module resolves an operator-supplied label
(env or workspace config), the real host facts and the reachable address, and
the API exposes the snapshot to the client.

Resolution order for the label: ``PARTNER_BACKEND_LABEL`` env →
``<workspace>/config/partner_config.json`` (``runtime.backend_label`` /
``console.backend_label`` / ``backend.label``) → the real hostname.
"""
from __future__ import annotations

import json
import os
import platform
import socket
from pathlib import Path
from typing import Any


def _workspace_config(workspace: Any) -> dict:
    try:
        data = json.loads((Path(str(workspace)) / "config" / "partner_config.json")
                          .read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _configured_label(config: dict) -> str:
    for section, key in (("runtime", "backend_label"),
                         ("console", "backend_label"),
                         ("backend", "label")):
        value = config.get(section)
        if isinstance(value, dict):
            label = str(value.get(key) or "").strip()
            if label:
                return label
    return ""


def _configured_kind(config: dict) -> str:
    value = config.get("runtime")
    if isinstance(value, dict):
        kind = str(value.get("backend_kind") or "").strip().lower()
        if kind:
            return kind
    return ""


def backend_snapshot(workspace: Any = None, *, request_host: str = "") -> dict:
    """Facts the console shows in place of the old hardcoded admin/health text."""

    config = _workspace_config(workspace) if workspace else {}
    hostname = socket.gethostname()
    label = (str(os.environ.get("PARTNER_BACKEND_LABEL") or "").strip()
             or _configured_label(config)
             or hostname)
    kind = (str(os.environ.get("PARTNER_BACKEND_KIND") or "").strip().lower()
            or _configured_kind(config)
            or ("local" if label.lower() in {"localhost", "本机", "本地电脑"} else "host"))
    return {
        "label": label,
        "kind": kind,
        "hostname": hostname,
        "os": platform.system() or "",
        "python": platform.python_version(),
        "address": str(request_host or "").strip(),
    }
