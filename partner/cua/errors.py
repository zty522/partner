"""Stable error codes for Computer Use (CUA)."""
from __future__ import annotations


class CuaError(Exception):
    def __init__(self, code: str, message: str = "", status: int = 400):
        self.code = str(code or "cua_error")
        self.message = str(message or self.code)
        self.status = int(status or 400)
        super().__init__(f"{self.code}: {self.message}")


__all__ = ["CuaError"]
