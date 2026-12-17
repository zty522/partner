"""Sensitive-data redaction and scrubbing for the data base.

Reuses the existing credential patterns in :mod:`partner.ops.credentials`
(``SECRET_PATTERNS`` / ``redact``) and adds a small, conservative PII pattern
set (e-mail, phone numbers, Chinese ID numbers, card-like digit runs).  The
same helpers are applied on import (projection never stores raw secrets),
on explicit scrub/redact commands, and on every export.

Rules are intentionally deterministic: same input -> same output, so export
checksums and tests are reproducible.  The redaction log records rule names
and hashes, never the matched secret itself.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from partner.ops.credentials import SECRET_PATTERNS, redact as _redact_secrets

#: Key names whose values are always masked regardless of content.
SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|"
    r"authorization|private[-_]?key|session[-_]?token)",
    re.IGNORECASE,
)

PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("pii_email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("pii_phone_cn", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("pii_phone_intl", re.compile(r"(?<!\d)\+\d{1,3}[\s-]?\d{6,12}(?!\d)")),
    ("pii_id_cn", re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")),
    ("pii_card_like", re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")),
    ("pii_ipv4", re.compile(r"(?<![\d.])(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?![\d.])")),
]

#: Combined rule book used by both scan and scrub.
SECRET_RULES: list[tuple[str, re.Pattern[str]]] = [
    (f"secret_pattern_{idx}", pattern) for idx, pattern in enumerate(SECRET_PATTERNS)
] + PII_PATTERNS

REDACTED = "***"
MAX_DEPTH = 8
MAX_STRING = 20000


@dataclass(frozen=True)
class Finding:
    rule: str
    count: int

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "count": self.count}


def scan_text(text: Any) -> list[Finding]:
    """Return the sensitive-data rules matched by ``text`` (counts only).

    Existing redaction placeholders (``***``) are ignored so the function is
    safe to run on already-scrubbed text (idempotent scrub verification).
    """
    value = str(text or "").replace(REDACTED, " ")
    findings: list[Finding] = []
    for rule, pattern in SECRET_RULES:
        count = len(pattern.findall(value))
        if count:
            findings.append(Finding(rule=rule, count=count))
    return findings


def redact_text(value: Any, *, replacement: str = REDACTED, limit: int = MAX_STRING) -> str:
    """Scrub secrets and PII from one string; deterministic and idempotent."""
    text = str(value if value is not None else "")
    text = _redact_secrets(text, replacement=replacement)
    for _rule, pattern in PII_PATTERNS:
        text = pattern.sub(replacement, text)
    if len(text) > limit:
        text = text[:limit] + f"…(clipped, {len(text)} chars)"
    return text


def redact_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively scrub a JSON-like value. Sensitive keys are masked whole."""
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if SENSITIVE_KEY_RE.search(key_text):
                out[key_text] = REDACTED
            else:
                out[key_text] = redact_value(item, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_value(item, depth=depth + 1) for item in list(value)]
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(repr(value))


def scan_value(value: Any, *, path: str = "", depth: int = 0) -> list[tuple[str, str]]:
    """Return ``(path, rule)`` pairs for sensitive content in a JSON value."""
    hits: list[tuple[str, str]] = []
    if depth > MAX_DEPTH:
        return hits
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key)
            child = f"{path}.{key_text}" if path else key_text
            if SENSITIVE_KEY_RE.search(key_text) and item not in (None, "", REDACTED):
                hits.append((child, "sensitive_key"))
            hits.extend(scan_value(item, path=child, depth=depth + 1))
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            hits.extend(scan_value(item, path=f"{path}[{idx}]", depth=depth + 1))
    elif isinstance(value, str):
        for finding in scan_text(value):
            hits.append((path or "$", finding.rule))
    return hits


def redact_record_payload(payload: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
    """Redact one payload and return ``(clean_payload, changed_leaf_count)``."""
    raw_json = __import__("json").dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    clean = redact_value(dict(payload))
    clean_json = __import__("json").dumps(clean, ensure_ascii=False, sort_keys=True, default=str)
    changed = 0 if raw_json == clean_json else 1
    return clean, changed


__all__ = [
    "Finding", "PII_PATTERNS", "REDACTED", "SECRET_RULES", "SENSITIVE_KEY_RE",
    "redact_record_payload", "redact_text", "redact_value", "scan_text", "scan_value",
]
