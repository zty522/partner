"""Typed errors for the session log layer.

The session log is a hard contract: a corrupt or unknown log must fail loudly
instead of being silently repaired, so every failure raises :class:`SessionError`
with a stable machine-readable ``code``.
"""
from __future__ import annotations

from typing import Dict

ERR_SESSION_CORRUPT = "ERR_SESSION_CORRUPT"
ERR_SESSION_NOT_FOUND = "ERR_SESSION_NOT_FOUND"
ERR_SESSION_SCHEMA = "ERR_SESSION_SCHEMA"

ERROR_CODES = frozenset(
    {ERR_SESSION_CORRUPT, ERR_SESSION_NOT_FOUND, ERR_SESSION_SCHEMA}
)


class SessionError(Exception):
    """Error raised by the session log / projection layer.

    Attributes:
        code: one of :data:`ERROR_CODES` (stable API, safe to branch on).
        message: human readable explanation.
    """

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError("unknown session error code: %r" % (code,))
        self.code = code
        self.message = message
        super().__init__("%s: %s" % (code, message))

    def to_dict(self) -> Dict[str, str]:
        return {"code": self.code, "message": self.message}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "SessionError(code=%r, message=%r)" % (self.code, self.message)
