"""Single model-fingerprint policy for CUA audit records.

Precedence: explicit config fingerprint (unless empty/unknown) -> requested
model -> actual provider model -> "unknown".  This keeps chat, agent API and
direct bridge runs on one auditable value.
"""
from __future__ import annotations

from typing import Any

from .config import load_config


def model_fingerprint(workspace: str | Any, *, requested_model: str = "",
                      actual_model: str = "", config: dict[str, Any] | None = None) -> str:
    cfg = config if isinstance(config, dict) else load_config(workspace)
    configured = str(cfg.get("model_fingerprint") or "").strip()
    if configured and configured.lower() != "unknown":
        return configured[:120]
    for value in (requested_model, actual_model):
        text = str(value or "").strip()
        if text:
            return text[:120]
    return "unknown"


__all__ = ["model_fingerprint"]
