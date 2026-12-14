"""Register the CUA tool into an existing ToolRegistry/ToolPipeline."""
from __future__ import annotations

from typing import Any

from .config import cua_enabled


def register_cua_tool(registry: Any, workspace: str | Any) -> bool:
    """Register ``computer_use`` only when config explicitly enables CUA."""
    if not cua_enabled(workspace):
        return False
    if getattr(registry, "has", lambda _name: False)("computer_use"):
        return True
    from .tool import ComputerUseTool

    registry.register(ComputerUseTool(workspace))
    return True


__all__ = ["register_cua_tool"]
