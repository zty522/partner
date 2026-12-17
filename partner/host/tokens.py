"""Host API token helpers (stdlib only; workspace-scoped 0600 token)."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

TOKEN_ENV = "PARTNER_HOST_TOKEN"
TOKEN_REL = Path("state") / "host" / "token"


def token_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / TOKEN_REL


def read_host_token(workspace: str | Path) -> str:
    env = str(os.environ.get(TOKEN_ENV) or "").strip()
    if env:
        return env
    path = token_path(workspace)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_host_token(workspace: str | Path) -> str:
    """Create a 0600 host token under the workspace when none exists."""
    existing = read_host_token(workspace)
    if existing:
        return existing
    path = token_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = "host_" + secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


__all__ = ["TOKEN_ENV", "TOKEN_REL", "token_path", "read_host_token", "ensure_host_token"]
