"""Credential references and redaction (G11).

Secrets never appear in logs, receipts or docs: code carries a *reference*
(``secret://NAME`` / ``env:NAME``) and resolves it only at the call site.  The
value is never returned by ``describe``; ``redact`` scrubs free text.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple

REF_RE = re.compile(r"^(?:secret|cred|env)://([A-Za-z_][A-Za-z0-9_]{0,63})$")
ENV_RE = re.compile(r"^env:([A-Za-z_][A-Za-z0-9_]{0,63})$")
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;]{4,}"),
    re.compile(r"(?i)authorization:\s*bearer\s+\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
]


class CredentialError(RuntimeError):
    pass


@dataclass(frozen=True)
class CredentialRef:
    name: str

    @classmethod
    def parse(cls, value: Any) -> "CredentialRef":
        text = str(value or "").strip()
        match = ENV_RE.match(text) or REF_RE.match(text)
        if not match:
            raise CredentialError(
                "credential must be a reference like secret://NAME or env:NAME, never a literal value")
        return cls(match.group(1))

    def describe(self) -> dict[str, str]:
        return {"ref": f"secret://{self.name}", "state": "reference"}


def resolve(value: Any, *, environ: Optional[Mapping[str, str]] = None) -> str:
    """Resolve a credential reference from the environment."""

    ref = CredentialRef.parse(value)
    env = os.environ if environ is None else environ
    secret = str(env.get(ref.name) or "")
    if not secret:
        raise CredentialError(f"credential {ref.name} is not set in the environment")
    return secret


def redact(text: Any, *, replacement: str = "***") -> str:
    value = str(text or "")
    for pattern in SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def assert_clean(value: Any) -> Tuple[bool, str]:
    """True when the text carries no obvious secret; reason otherwise."""

    text = str(value or "")
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return False, f"secret-like pattern detected: {pattern.pattern}"
    return True, ""


def redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, Mapping):
            out[str(key)] = redact_mapping(value)
        elif isinstance(value, (list, tuple)):
            out[str(key)] = [redact(item) if isinstance(item, str) else item for item in value]
        elif isinstance(value, str):
            out[str(key)] = redact(value)
        else:
            out[str(key)] = value
    return out


__all__ = ["CredentialError", "CredentialRef", "assert_clean", "redact",
           "redact_mapping", "resolve"]
