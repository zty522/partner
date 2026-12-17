"""Secret / PII scanning, redaction and config/dependency deny-list checks.

P1 (safety base) reuses the patterns already proven in the codebase:

* ``partner/cua/redact.py`` (Bearer / key-value / email redaction);
* ``partner/ops/credentials.py`` (token shapes, PEM private keys, reference
  style ``env:NAME`` / ``secret://NAME``).

Everything here is stdlib-only and deterministic.  Scanners never return the
raw secret value: findings carry a masked preview at most (``sk-…***``).
Redaction is heuristic (regex based), not a substitute for keeping secrets out
of the workspace in the first place -- see ``REPORT.md`` gaps.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|"
    r"authorization|private[-_]?key|client[-_]?secret|refresh[-_]?token)",
    re.IGNORECASE,
)

#: Reference forms that are safe to keep verbatim in config / requirements.
SAFE_REFERENCE_RE = re.compile(
    r"^(?:env:[A-Za-z_][A-Za-z0-9_]{0,63}|secret://[A-Za-z_][A-Za-z0-9_]{0,63}|"
    r"cred://[A-Za-z_][A-Za-z0-9_]{0,63}|\$\{[A-Za-z_][A-Za-z0-9_]{0,63}\}|"
    r"\$\{?[A-Z][A-Z0-9_]*\}?|\*\*\*|<[^<>]{1,40}>|)$"
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<![\d.])(?:\+?86[- ]?)?1[3-9]\d{9}(?![\d.])")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{6,}=*")
_KEY_VALUE_RE = re.compile(
    r"(?i)\b(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|"
    r"authorization|private[-_]?key)\s*([:=])\s*(?!//)([^\s,;\"'`]{4,})"
)
_URL_CRED_RE = re.compile(
    r"([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@", re.IGNORECASE
)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]{20,}?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
# Standalone token shapes (never include a bare "token" word; key=value covers it).
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("private_key_marker", re.compile(r"BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY")),
    ("generic_bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*")),
)
# Private absolute paths (home directories / user profiles).  Redacted to
# ``<home>`` so the file layout stays readable without leaking the user name.
_PRIVATE_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![\w.-])/(?:export/)?home/[A-Za-z0-9._-]+"),
    re.compile(r"(?<![\w.-])/Users/[A-Za-z0-9._-]+"),
    re.compile(r"(?<![\w.-])/root(?=/|\b)"),
    re.compile(r"(?i)\b[A-Za-z]:\\Users\\[A-Za-z0-9._ -]+"),
)
_PLACEHOLDER_RE = re.compile(
    r"(\[redacted[^\]]*\]|\*\*\*|<home>|<workspace>|<private-path>|<redacted>|REDACTED|"
    r"env:[A-Za-z_][A-Za-z0-9_]*|secret://[A-Za-z_][A-Za-z0-9_]*)"
)

#: Default deny-list for dependency manifests (typosquat / known-bad names are
#: workspace-configurable via ``integrity.deny_packages``).
DEFAULT_DENY_PACKAGES: tuple[str, ...] = (
    "python3-pip",
    "pip-install",
    "colourama",
    "urlib3",
    "reqeusts",
    "crypt0graphy",
)
DEFAULT_ALLOWED_SOURCES: tuple[str, ...] = ("pypi.org", "files.pythonhosted.org")


@dataclass(frozen=True)
class SecretFinding:
    kind: str
    rule: str
    severity: str  # "high" | "medium"
    offset: int
    length: int
    masked: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "rule": self.rule,
            "severity": self.severity,
            "offset": self.offset,
            "length": self.length,
            "masked": self.masked,
        }


def _mask(value: str) -> str:
    """Return a non-reversible preview: first 3 chars + length only."""
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 6:
        return "***"
    return f"{text[:3]}…***({len(text)} chars)"


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def scan_text(text: Any, *, workspace: str | Path | None = None) -> list[SecretFinding]:
    """Find secret / PII patterns.  Never returns raw secret material."""
    raw = str(text if text is not None else "")
    findings: list[SecretFinding] = []
    seen: set[tuple[int, int, str]] = set()

    def add(kind: str, rule: str, severity: str, start: int, end: int, value: str) -> None:
        key = (start, end, kind)
        if key in seen:
            return
        seen.add(key)
        findings.append(
            SecretFinding(kind=kind, rule=rule, severity=severity,
                          offset=start, length=end - start, masked=_mask(value))
        )

    for match in _PEM_RE.finditer(raw):
        add("private_key", "pem_private_key", "high", match.start(), match.end(), match.group(0))
    for kind, pattern in _TOKEN_PATTERNS:
        for match in pattern.finditer(raw):
            add(kind, kind, "high", match.start(), match.end(), match.group(0))
    for match in _URL_CRED_RE.finditer(raw):
        add("url_credentials", "url_credentials", "high",
            match.start(), match.end(), match.group(0))
    for match in _KEY_VALUE_RE.finditer(raw):
        value = match.group(3)
        if SAFE_REFERENCE_RE.match(value) or _PLACEHOLDER_RE.fullmatch(value):
            continue
        if value.lower() in {"bearer", "basic", "token", "digest"}:
            continue  # scheme word; the credential is covered by _BEARER_RE / token patterns
        add("key_value_secret", "key_value_secret", "high",
            match.start(3), match.end(3), value)
    for match in _BEARER_RE.finditer(raw):
        add("bearer_token", "bearer_token", "high",
            match.start(), match.end(), match.group(0))
    for match in _EMAIL_RE.finditer(raw):
        add("email", "email_address", "medium", match.start(), match.end(), match.group(0))
    for match in _PHONE_RE.finditer(raw):
        add("phone", "cn_mobile", "medium", match.start(), match.end(), match.group(0))
    for pattern in _PRIVATE_PATH_PATTERNS:
        for match in pattern.finditer(raw):
            add("private_path", "private_path", "medium",
                match.start(), match.end(), match.group(0))
    if workspace:
        ws = str(Path(workspace).expanduser())
        if ws and len(ws) > 3:
            start = raw.find(ws)
            while start >= 0:
                add("workspace_path", "workspace_path", "medium",
                    start, start + len(ws), ws)
                start = raw.find(ws, start + len(ws))
    findings.sort(key=lambda item: (item.offset, item.kind))
    return findings


def contains_secret(text: Any, *, workspace: str | Path | None = None) -> bool:
    return any(item.severity == "high" for item in scan_text(text, workspace=workspace))


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


def _redact_key_value(match: re.Match[str]) -> str:
    value = match.group(3)
    if SAFE_REFERENCE_RE.match(value) or _PLACEHOLDER_RE.fullmatch(value):
        return match.group(0)
    if value.lower() in {"bearer", "basic", "token", "digest"}:
        # Scheme word; the credential itself is handled by _BEARER_RE.
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}***"


def redact_text(text: Any, *, workspace: str | Path | None = None,
                max_chars: int | None = None) -> str:
    """Scrub secrets / PII / private paths from free text."""
    value = str(text if text is not None else "")
    if workspace:
        ws = str(Path(workspace).expanduser())
        if ws and len(ws) > 3:
            value = value.replace(ws, "<workspace>")
            try:
                resolved = str(Path(workspace).expanduser().resolve())
                if resolved != ws:
                    value = value.replace(resolved, "<workspace>")
            except OSError:
                pass
    value = _PEM_RE.sub("[redacted-private-key]", value)
    value = _URL_CRED_RE.sub(r"\1<redacted>:<redacted>@", value)
    value = _BEARER_RE.sub("Bearer ***", value)
    value = _KEY_VALUE_RE.sub(_redact_key_value, value)
    for _kind, pattern in _TOKEN_PATTERNS:
        value = pattern.sub("[redacted-token]", value)
    value = _EMAIL_RE.sub("[redacted-email]", value)
    value = _PHONE_RE.sub("[redacted-phone]", value)
    for pattern in _PRIVATE_PATH_PATTERNS:
        value = pattern.sub("<home>", value)
    if max_chars is not None and len(value) > int(max_chars):
        value = value[: int(max_chars)] + f"…(clipped, {len(value)} chars)"
    return value


def redact_mapping(value: Any, *, workspace: str | Path | None = None,
                   depth: int = 0, max_chars: int = 400) -> Any:
    """Recursively redact a JSON-like mapping / list / scalar."""
    if depth > 8:
        return "…"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_text = redact_text(str(key), workspace=workspace, max_chars=120)
            if SENSITIVE_KEY_RE.search(str(key)):
                out[key_text] = "***"
            else:
                out[key_text] = redact_mapping(item, workspace=workspace,
                                               depth=depth + 1, max_chars=max_chars)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_mapping(item, workspace=workspace, depth=depth + 1,
                               max_chars=max_chars) for item in list(value)[:100]]
    if isinstance(value, str):
        return redact_text(value, workspace=workspace, max_chars=max_chars)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(repr(value), workspace=workspace, max_chars=max_chars)


def redact_payload(value: Any, *, workspace: str | Path | None = None,
                   max_chars: int = 400) -> Any:
    return redact_mapping(value, workspace=workspace, max_chars=max_chars)


def assert_clean(text: Any, *, workspace: str | Path | None = None) -> tuple[bool, list[dict[str, Any]]]:
    findings = scan_text(text, workspace=workspace)
    high = [item for item in findings if item.severity == "high"]
    return (not high), [item.to_dict() for item in findings]


# ---------------------------------------------------------------------------
# Config / dependency deny-list checks
# ---------------------------------------------------------------------------


def check_config_values(config: Any, *, path: str = "", workspace: str | Path | None = None) -> dict[str, Any]:
    """Deny-list / literal-secret checks for a safety (or any) JSON config.

    A secret-looking key may carry a reference (``env:NAME`` / ``secret://NAME``
    / ``***``) but never a literal value.
    """
    findings: list[dict[str, Any]] = []

    def walk(node: Any, prefix: str, depth: int) -> None:
        if depth > 8:
            return
        if isinstance(node, Mapping):
            for raw_key, item in node.items():
                key = str(raw_key)
                where = f"{prefix}.{key}" if prefix else key
                if SENSITIVE_KEY_RE.search(key) and not isinstance(item, (Mapping, list, tuple)):
                    if isinstance(item, str):
                        if item.strip() and not SAFE_REFERENCE_RE.match(item.strip()):
                            findings.append({
                                "rule": "config_literal_secret", "severity": "high",
                                "path": where,
                                "detail": "secret-like key carries a literal value; use env:NAME/secret://NAME",
                            })
                    elif item not in (None, ""):
                        findings.append({
                            "rule": "config_literal_secret", "severity": "high",
                            "path": where, "detail": "secret-like key carries a non-reference value",
                        })
                walk(item, where, depth + 1)
        elif isinstance(node, (list, tuple)):
            for index, item in enumerate(node[:200]):
                walk(item, f"{prefix}[{index}]", depth + 1)
        elif isinstance(node, str):
            scan = scan_text(node, workspace=workspace)
            if any(item.severity == "high" for item in scan):
                findings.append({
                    "rule": "config_secret_value", "severity": "high",
                    "path": prefix or "$",
                    "detail": "config value contains a token/secret-like string",
                })

    walk(config, path, 0)
    return {"ok": not any(item["severity"] == "high" for item in findings),
            "findings": findings}


def _norm_package(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _host_allowed(host: str, allowed: Iterable[str]) -> bool:
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return False
    for entry in allowed:
        candidate = str(entry or "").strip().lower().rstrip(".")
        if not candidate:
            continue
        if candidate.startswith("*."):
            if host.endswith(candidate[1:]) and host != candidate[1:]:
                return True
        elif host == candidate or host.endswith("." + candidate):
            return True
    return False


def _url_host_scheme(url: str) -> tuple[str, str]:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return "", ""
    return (parsed.scheme or "").lower(), (parsed.hostname or "").lower()


def audit_requirements(
    text: str,
    *,
    allowed_sources: Iterable[str] | None = None,
    deny_packages: Iterable[str] | None = None,
    require_hashes: bool = False,
) -> dict[str, Any]:
    """Static (no-network) audit of a requirements/lock file.

    Flags: direct URLs / VCS / local paths, untrusted or plaintext indexes,
    ``--trusted-host``, literal secrets, deny-listed packages, unpinned
    requirements and (optionally) missing ``--hash=sha256:`` entries.
    """
    allowed = tuple(allowed_sources if allowed_sources is not None else DEFAULT_ALLOWED_SOURCES)
    denied = {_norm_package(name) for name in (deny_packages if deny_packages is not None else DEFAULT_DENY_PACKAGES)}
    raw = str(text or "")
    findings: list[dict[str, Any]] = []
    packages: list[str] = []
    hashes_present = False
    lock_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # Join physical continuation lines so ``--hash`` entries stay with a pkg.
    logical: list[tuple[int, str]] = []
    buffer = ""
    start_line = 0
    for index, line in enumerate(raw.splitlines(), start=1):
        if not buffer:
            start_line = index
        stripped = line.rstrip()
        if stripped.endswith("\\"):
            buffer += stripped[:-1] + " "
            continue
        buffer += stripped
        logical.append((start_line, buffer))
        buffer = ""
    if buffer:
        logical.append((start_line, buffer))

    def add(rule: str, severity: str, line: int, detail: str) -> None:
        findings.append({"rule": rule, "severity": severity, "line": line,
                         "detail": redact_text(detail, max_chars=240)})

    for line_no, raw_line in logical:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "--hash=" in line or "--hash " in line:
            hashes_present = True
        for secret in scan_text(line):
            if secret.severity == "high":
                add("dependency_secret", "high", line_no,
                    "literal secret/token found in requirements line")
        if line.startswith("-"):
            option = line.split()[0]
            parts = line.split()
            if option in {"--index-url", "-i", "--extra-index-url"}:
                url = parts[1] if len(parts) > 1 else ""
                scheme, host = _url_host_scheme(url)
                if scheme != "https":
                    add("dependency_index_untrusted", "high", line_no,
                        f"index URL must be https: {scheme or 'missing scheme'}")
                elif not _host_allowed(host, allowed):
                    add("dependency_index_untrusted", "high", line_no,
                        f"index host not allowed: {host or '?'}")
            elif option in {"--trusted-host", "-t"}:
                add("dependency_trusted_host", "high", line_no,
                    f"--trusted-host disables TLS verification: {parts[1] if len(parts) > 1 else ''}")
            elif option in {"--find-links", "-f"}:
                url = parts[1] if len(parts) > 1 else ""
                scheme, host = _url_host_scheme(url)
                if scheme in {"http", "https"}:
                    if scheme != "https" or not _host_allowed(host, allowed):
                        add("dependency_find_links_untrusted", "high", line_no,
                            f"find-links source not allowed: {url}")
                elif scheme == "" and not Path(url).is_absolute():
                    pass  # relative local path; caller may still restrict
                else:
                    add("dependency_find_links_untrusted", "high", line_no,
                        f"find-links local/unsupported source: {url}")
            elif option in {"-e", "--editable"}:
                add("dependency_editable", "medium", line_no,
                    "editable requirement skipped in integrity checks")
            elif option == "--require-hashes":
                hashes_present = True
            continue
        # Drop inline comments and environment markers for parsing.
        body = line.split(" #", 1)[0].strip()
        if not body:
            continue
        inline_marker = body.split(";", 1)[0].strip()
        # Direct URL / VCS / local path.
        direct = re.search(r"@\s*(\S+)", inline_marker)
        target = direct.group(1) if direct else ""
        if target or re.match(r"^(?:https?|git\+|file:|\.{0,2}/)", inline_marker):
            if not target:
                target = inline_marker
            # Strip PEP 508 hash fragment before host parsing.
            clean_url = target.split("#", 1)[0]
            scheme, host = _url_host_scheme(clean_url)
            if scheme in {"http", "https"}:
                allows = _host_allowed(host, allowed)
                has_fragment_hash = "#sha256=" in target.lower()
                if not allows:
                    add("dependency_untrusted_source", "high", line_no,
                        f"direct URL host not allowed: {host or '?'}")
                elif not has_fragment_hash and not hashes_present:
                    add("dependency_unpinned_url", "high", line_no,
                        "direct URL without #sha256= fragment is unpinned")
                else:
                    add("dependency_direct_url", "medium", line_no,
                        "direct URL dependency (allowed source)")
            elif scheme.startswith("git+"):
                base = clean_url[4:]
                gscheme, ghost = _url_host_scheme(base)
                gscheme = gscheme or "ssh"
                if gscheme not in {"https", "ssh"} or not _host_allowed(ghost, allowed):
                    add("dependency_untrusted_source", "high", line_no,
                        f"VCS dependency source not allowed: {gscheme}://{ghost or '?'}")
                else:
                    add("dependency_direct_url", "medium", line_no,
                        "direct VCS dependency (allowed source)")
            else:
                add("dependency_local_path", "high", line_no,
                    "local path / file requirement is not integrity-verifiable")
            name = inline_marker.split("@", 1)[0].strip()
            name = re.split(r"[\[<>=!~;]", name, maxsplit=1)[0].strip()
            if name:
                packages.append(_norm_package(name))
                if _norm_package(name) in denied:
                    add("dependency_denied_package", "high", line_no,
                        f"package is on the deny list: {name}")
            continue
        # Regular requirement.
        name = re.split(r"[\[<>=!~;@\s]", inline_marker, maxsplit=1)[0].strip()
        if not name:
            continue
        norm = _norm_package(name)
        packages.append(norm)
        if norm in denied:
            add("dependency_denied_package", "high", line_no,
                f"package is on the deny list: {name}")
        pinned = "==" in inline_marker or "===" in inline_marker
        has_hash = "--hash=" in line or "--hash " in line
        if not pinned:
            add("dependency_unpinned", "medium", line_no,
                f"requirement is not pinned with ==: {name}")
        elif require_hashes and not has_hash:
            add("dependency_missing_hash", "high", line_no,
                f"pinned requirement lacks --hash=sha256: {name}")
    ok = not any(item["severity"] == "high" for item in findings)
    return {
        "ok": ok,
        "findings": findings,
        "packages": packages,
        "hashes_present": hashes_present,
        "require_hashes": bool(require_hashes),
        "lock_hash": lock_hash,
        "allowed_sources": list(allowed),
    }


def audit_requirements_file(path: str | Path, **kwargs: Any) -> dict[str, Any]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "findings": [{"rule": "requirements_unreadable", "severity": "high",
                                           "line": 0, "detail": f"{type(exc).__name__}: {exc}"}],
                "packages": [], "hashes_present": False, "lock_hash": "", "path": str(path)}
    result = audit_requirements(text, **kwargs)
    result["path"] = str(path)
    return result


def check_dependency_name(name: str, *, deny_packages: Iterable[str] | None = None) -> bool:
    denied = {_norm_package(item) for item in (deny_packages if deny_packages is not None else DEFAULT_DENY_PACKAGES)}
    return _norm_package(name) not in denied


def redact_file(source: str | Path, target: str | Path | None = None, *,
                workspace: str | Path | None = None) -> dict[str, Any]:
    """Redact a text log/evidence file; writes ``<name>.redacted`` by default."""
    src = Path(source)
    raw = src.read_text(encoding="utf-8", errors="replace")
    redacted = redact_text(raw, workspace=workspace)
    dst = Path(target) if target is not None else src.with_suffix(src.suffix + ".redacted")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(redacted, encoding="utf-8")
    return {"source": str(src), "target": str(dst),
            "findings": len(scan_text(raw, workspace=workspace)),
            "changed": redacted != raw}


__all__ = [
    "DEFAULT_ALLOWED_SOURCES",
    "DEFAULT_DENY_PACKAGES",
    "SAFE_REFERENCE_RE",
    "SENSITIVE_KEY_RE",
    "SecretFinding",
    "assert_clean",
    "audit_requirements",
    "audit_requirements_file",
    "check_config_values",
    "check_dependency_name",
    "contains_secret",
    "redact_file",
    "redact_mapping",
    "redact_payload",
    "redact_text",
    "scan_text",
]
