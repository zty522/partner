"""File / command / network sandbox validators.

These are **application-level** validators: they inspect arguments before a
tool runs (and can scrub a subprocess environment).  They do NOT create an OS
isolation boundary (no seccomp, bubblewrap, Windows AppContainer, filesystem
ACLs or firewall).  See :func:`os_limits_report` for the honest scope.

Used by :mod:`partner.safety.policy` for capability decisions and directly by
callers that want to validate a path / command / URL on its own.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import shlex
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import secrets as _secrets


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    reason: str = ""
    rule: str = ""
    resolved: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "rule": self.rule,
            "resolved": self.resolved,
            "details": dict(self.details),
        }


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def normalize_workspace(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve()


def match_glob(relative: str, pattern: str) -> bool:
    """Match a workspace-relative POSIX path against a glob-ish deny pattern."""
    rel = str(relative or "").replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    pat = str(pattern or "").replace("\\", "/").strip()
    if not pat:
        return False
    if fnmatch.fnmatch(rel, pat):
        return True
    parts = [part for part in rel.split("/") if part]
    if pat.startswith("**/") and not pat.endswith("/**"):
        sub = pat[3:]
        if any(fnmatch.fnmatch("/".join(parts[i:]), sub) for i in range(len(parts))):
            return True
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if prefix.startswith("**/"):
            prefix = prefix[3:]
            return any(part == prefix for part in parts)
        if prefix:
            return rel == prefix or rel.startswith(prefix + "/")
        return True
    if "/" not in pat and parts and fnmatch.fnmatch(parts[-1], pat):
        return True
    return False


def _windows_drive(raw: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", raw)) or raw.startswith("\\\\")


def resolve_path(
    workspace: str | Path,
    raw: Any,
    *,
    extra_roots: Iterable[str | Path] = (),
    allow_outside: bool = False,
) -> CheckResult:
    """Resolve a user/tool path safely under the workspace root.

    Rejects NUL bytes, paths resolving outside the workspace (including via
    symlinks), and non-expanded absolute paths outside configured extra roots.
    Relative paths resolve against the workspace.  ``~`` is treated literally
    (not expanded) so a tool cannot escape via ``~/``.
    """
    root = normalize_workspace(workspace)
    text = str(raw if raw is not None else "")
    if not text.strip():
        return CheckResult(False, "path is empty", "path_empty")
    if "\x00" in text:
        return CheckResult(False, "path contains a NUL byte", "path_nul")
    if _windows_drive(text):
        return CheckResult(False, f"absolute drive path is outside the workspace: {text!r}",
                           "path_outside_workspace")
    lexical_abs = Path(text).is_absolute()
    candidate = Path(text) if lexical_abs else (root / text)
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        return CheckResult(False, f"path cannot be resolved: {type(exc).__name__}", "path_unresolvable")
    roots = [root]
    for extra in extra_roots or ():
        extra_text = str(extra or "").strip()
        if not extra_text:
            continue
        extra_path = Path(extra_text)
        if not extra_path.is_absolute():
            extra_path = root / extra_path
        try:
            roots.append(extra_path.expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            continue
    inside = any(resolved == base or resolved.is_relative_to(base) for base in roots)
    if not inside and not allow_outside:
        try:
            lexical = Path(os.path.normpath(str(candidate)))
            lexical_inside = lexical == root or lexical.is_relative_to(root)
        except (OSError, RuntimeError, ValueError):
            lexical_inside = False
        rule = "symlink_escape" if lexical_inside else "path_outside_workspace"
        return CheckResult(False, f"path resolves outside the workspace: {text!r}", rule,
                           resolved=str(resolved))
    rel = ""
    for base in roots:
        if resolved == base:
            rel = "."
            break
        if resolved.is_relative_to(base):
            rel = resolved.relative_to(base).as_posix()
            break
    return CheckResult(True, "", "path_ok", resolved=str(resolved),
                       details={"relative": rel, "root": str(root)})


def validate_path(
    workspace: str | Path,
    raw: Any,
    *,
    mode: str = "read",
    deny: Iterable[str] = (),
    extra_roots: Iterable[str | Path] = (),
    allow_outside: bool = False,
) -> CheckResult:
    """Resolve + deny-list check for a read or write path."""
    result = resolve_path(workspace, raw, extra_roots=extra_roots, allow_outside=allow_outside)
    if not result.ok:
        return result
    rel = str(result.details.get("relative") or "")
    for pattern in deny or ():
        if match_glob(rel, pattern):
            return CheckResult(
                False,
                f"path matches {mode} deny rule {pattern!r}: {rel}",
                f"path_denied_{mode}", resolved=result.resolved,
                details={"relative": rel, "pattern": pattern},
            )
    return result


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

DEFAULT_COMMAND_PATTERNS: tuple[tuple[str, str], ...] = (
    ("rm_rf_root", r"\brm\s+(?:-[A-Za-z]*[rf][A-Za-z]*\s+)+(?:--no-preserve-root\s+)?/(?:\s|$|\*)"),
    ("rm_rf_home", r"\brm\s+(?:-[A-Za-z]*[rf][A-Za-z]*\s+)+(?:~|\$HOME|/home|/export|/etc|/usr|/var|/root)(?:/|\s|$)"),
    ("rm_rf_glob", r"\brm\s+(?:-[A-Za-z]*[rf][A-Za-z]*\s+)+(?:\*|\.|\.\.)(?:\s|$)"),
    ("mkfs", r"\bmkfs(?:\.[a-z0-9]+)?\b"),
    ("dd_device", r"\bdd\b[^\n]*\bof=/dev/"),
    ("fork_bomb", r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    ("shutdown", r"(?:^|[;&|]\s*)(?:shutdown|reboot|poweroff|halt|init\s+[06])\b"),
    ("chmod_root", r"\bchmod\s+(?:-[A-Za-z]+\s+)*(?:777|a\+rwx)\s+/(?:\s|$)"),
    ("chown_root", r"\bchown\s+(?:-[A-Za-z]+\s+)*[^\s]+\s+/(?:\s|$)"),
    ("windows_format", r"(?:^|[;&|]\s*)(?:format|diskpart)\s+[a-z]:", ),
    ("windows_del", r"\b(?:del\s+/[fsq]|rd\s+/s|rmdir\s+/s)\b"),
    ("powershell_encoded", r"\bpowershell(?:\.exe)?\b[^\n]*-(?:enc|encodedcommand)\b"),
    ("certutil_download", r"\bcertutil(?:\.exe)?\b[^\n]*-urlcache\b"),
    ("bitsadmin", r"\bbitsadmin(?:\.exe)?\b"),
    ("registry_modify", r"\breg(?:\.exe)?\s+(?:add|delete)\b"),
    ("net_user", r"\bnet(?:\.exe)?\s+user\b"),
    ("wmic", r"\bwmic(?:\.exe)?\s+"),
    ("pipe_to_shell", r"\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash|python[0-9.]*|perl|node|powershell)\b"),
    ("base64_pipe_shell", r"\bbase64\b[^\n|;]*-d[^\n|;]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh)\b"),
    ("eval_remote", r"\beval\s+[\"']?\$\((?:curl|wget)\b"),
    ("redirect_system", r"\b(?:cat|echo|printf|tee)\b[^\n;]*>\s*(?:/(?:etc|usr|bin|sbin|var|root|home|export|boot|dev)|[A-Za-z]:\\)"),
    ("sudo", r"(?:^|[;&|]\s*)sudo\b"),
)

_DEFAULT_ENV_DENY_RE = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|AUTH|SESSION|PRIVATE|BEARER)",
    re.IGNORECASE,
)
_DEFAULT_ENV_ALLOW = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE",
    "TMPDIR", "TEMP", "TMP", "PYTHONPATH", "SYSTEMROOT", "COMSPEC", "PATHEXT",
    "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "VIRTUAL_ENV",
})

_NETWORK_BINARIES = ("curl", "wget", "nc", "ncat", "netcat", "scp", "rsync", "ssh", "sftp", "ftp")


def _segments(command: str) -> list[str]:
    parts = re.split(r"\s*(?:&&|\|\||;|\n)\s*", command)
    out: list[str] = []
    for part in parts:
        for sub in re.split(r"\s*\|\s*", part):
            if sub.strip():
                out.append(sub.strip())
    return out


def validate_command(command: Any, *, config: Mapping[str, Any] | None = None,
                     workspace: str | Path | None = None) -> CheckResult:
    """Validate a shell command string against allow/deny/pattern policy."""
    cfg = dict(config or {})
    text = str(command if command is not None else "")
    if not text.strip():
        return CheckResult(False, "command is empty", "command_empty")
    if "\x00" in text:
        return CheckResult(False, "command contains a NUL byte", "command_nul")
    max_length = int(cfg.get("max_length") or 4000)
    if len(text) > max_length:
        return CheckResult(False, f"command exceeds {max_length} characters", "command_too_long")

    allow = [str(item) for item in (cfg.get("allow") or [])]
    deny = {str(item) for item in (cfg.get("deny") or [])}
    configured_patterns = [(f"cfg_{i}", str(item)) for i, item in enumerate(cfg.get("patterns") or [])]
    patterns = list(DEFAULT_COMMAND_PATTERNS) + configured_patterns

    try:
        tokens = shlex.split(text, posix=True)
    except ValueError:
        tokens = text.split()
    first_tokens: list[str] = []
    for segment in _segments(text):
        try:
            seg_tokens = shlex.split(segment, posix=True)
        except ValueError:
            seg_tokens = segment.split()
        if not seg_tokens:
            continue
        head = os.path.basename(seg_tokens[0]).lower()
        first_tokens.append(head)
        if head in deny:
            return CheckResult(False, f"command is on the deny list: {head}", "command_denied",
                               details={"segment": segment[:200], "command": head})
        if head in _NETWORK_BINARIES:
            sensitive = re.search(
                r"(?:\.ssh\b|id_rsa|id_ed25519|\.env\b|api[-_]?key|password|passwd|secret|credential|token)",
                segment, re.IGNORECASE)
            if sensitive:
                return CheckResult(
                    False,
                    f"network command appears to touch a sensitive path/secret: {sensitive.group(0)!r}",
                    "command_exfil_pattern", details={"command": head})
    for head in first_tokens:
        if allow and head not in allow:
            return CheckResult(False, f"command is not in the allowlist: {head}", "command_not_allowlisted",
                               details={"allow": allow})
    for rule, pattern in patterns:
        try:
            match = re.search(pattern, text, re.IGNORECASE)
        except re.error:
            continue
        if match:
            return CheckResult(False, f"command matches dangerous pattern {rule}: {match.group(0)[:120]!r}",
                               "command_pattern",
                               details={"pattern_rule": rule, "match": match.group(0)[:120]})
    return CheckResult(True, "", "command_ok", details={"segments": first_tokens})


def scrub_env(
    env: Mapping[str, str] | None = None,
    *,
    extra_deny: Iterable[str] = (),
    allow: Iterable[str] = (),
) -> dict[str, str]:
    """Return a copy of the environment with secret-looking variables removed.

    By default only a small allow-list of benign variables survives and every
    variable whose name looks secret-ish is removed; values that still scan as
    secrets are dropped as well.  Callers that launch subprocesses must opt in
    by passing the result as ``env=``; this module does not patch existing
    shell runners.
    """
    source = dict(os.environ if env is None else env)
    deny_extra = {str(name).upper() for name in extra_deny}
    allow_extra = {str(name).upper() for name in allow}
    out: dict[str, str] = {}
    for key, value in source.items():
        upper = str(key).upper()
        if upper in deny_extra:
            continue
        if _DEFAULT_ENV_DENY_RE.search(upper) and upper not in allow_extra:
            continue
        if upper not in _DEFAULT_ENV_ALLOW and upper not in allow_extra:
            # Unknown variables are dropped by default (fail closed); callers
            # can allow-list required names via ``allow``.
            continue
        text = str(value)
        if _secrets.contains_secret(text):
            continue
        out[str(key)] = text
    return out


def os_limits_report() -> dict[str, Any]:
    """Honest statement of what is enforced at app level vs OS level."""
    return {
        "enforcement": "application-level validators",
        "os_sandbox": False,
        "enforced_here": [
            "workspace root confinement + symlink-escape rejection",
            "read/write deny globs (secrets, approval policy, audit, ledger)",
            "command deny-list / allowlist / regex patterns / segmented head checks",
            "URL scheme, host allow/deny, loopback/private/metadata SSRF checks",
            "optional subprocess environment scrubbing helper (caller must use it)",
        ],
        "not_provided": [
            "seccomp / landlock / AppArmor profiles",
            "bubblewrap or Linux namespace isolation",
            "Windows AppContainer / job-object memory & CPU limits",
            "filesystem ACLs or OS read-only mounts",
            "network firewall / DNS pinning / socket-level egress enforcement",
            "process-tree kill / resource rlimits (callers should wrap subprocesses)",
        ],
        "note": (
            "A tool that ignores the pre-execution hooks or a bug inside a tool body can "
            "bypass these checks.  Real containment requires an OS sandbox on the host; "
            "this module documents that gap instead of claiming OS isolation."
        ),
    }


def safe_subprocess_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = scrub_env()
    for key, value in (extra or {}).items():
        upper = str(key).upper()
        if _DEFAULT_ENV_DENY_RE.search(upper):
            continue
        env[str(key)] = str(value)
    return env


# ---------------------------------------------------------------------------
# URLs / SSRF
# ---------------------------------------------------------------------------

_METADATA_HOSTS = frozenset({
    "metadata.google.internal", "metadata.goog", "instance-data",
    "169.254.169.254", "fd00:ec2::254",
})
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")


def _as_ip(host: str) -> ipaddress._BaseAddress | None:
    candidate = (host or "").strip().strip("[]")
    if not candidate:
        return None
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        pass
    # Decimal / hex / octal integer forms (e.g. 2130706433, 0x7f000001).
    try:
        if re.fullmatch(r"\d{1,10}", candidate):
            return ipaddress.ip_address(int(candidate, 10))
        if re.fullmatch(r"0x[0-9a-fA-F]{1,8}", candidate):
            return ipaddress.ip_address(int(candidate, 16))
        if re.fullmatch(r"0[0-7]{1,11}", candidate):
            return ipaddress.ip_address(int(candidate, 8))
    except (ValueError, OverflowError):
        return None
    return None


def _host_match(host: str, entries: Iterable[str]) -> bool:
    host = (host or "").strip().lower().rstrip(".")
    for raw in entries or ():
        entry = str(raw or "").strip().lower().rstrip(".")
        if not entry:
            continue
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and host != entry[1:]:
                return True
        elif host == entry or host.endswith("." + entry):
            return True
    return False


def _ip_is_blocked(ip: ipaddress._BaseAddress, *, allow_loopback: bool,
                   allow_private: bool, allow_metadata: bool) -> tuple[bool, str]:
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_loopback:
        return (False, "loopback") if allow_loopback else (True, "loopback_address")
    if ip.is_link_local:
        if str(ip) in {"169.254.169.254", "fd00:ec2::254"} and allow_metadata:
            return False, "metadata"
        return True, "link_local_address"
    if ip.is_unspecified:
        return True, "unspecified_address"
    if ip.is_multicast or ip.is_reserved:
        return True, "reserved_address"
    if ip.is_private:
        return (False, "private") if allow_private else (True, "private_address")
    return False, "public"


def validate_url(
    url: Any,
    *,
    config: Mapping[str, Any] | None = None,
    resolved_ips: Iterable[str] = (),
    workspace: str | Path | None = None,
) -> CheckResult:
    """Validate a URL against the network allow/deny + SSRF policy."""
    cfg = dict(config or {})
    text = str(url if url is not None else "").strip()
    if not text:
        return CheckResult(False, "URL is empty", "url_empty")
    if "\x00" in text or any(ch.isspace() for ch in text):
        return CheckResult(False, "URL contains whitespace/control characters", "url_malformed")
    max_length = int(cfg.get("max_url_length") or 2048)
    if len(text) > max_length:
        return CheckResult(False, f"URL exceeds {max_length} characters", "url_too_long")
    try:
        parsed = urllib.parse.urlparse(text)
        hostname = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        return CheckResult(False, f"URL cannot be parsed: {exc}", "url_malformed")
    scheme = (parsed.scheme or "").lower()
    allowed_schemes = [str(item).lower() for item in (cfg.get("allow_schemes") or ["https", "http"])]
    if scheme not in allowed_schemes:
        return CheckResult(False, f"URL scheme not allowed: {scheme or 'missing'!r}",
                           "network_scheme_denied")
    if not hostname:
        return CheckResult(False, "URL has no host", "url_malformed")
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        return CheckResult(False, "URL must not embed credentials", "network_url_credentials")
    if port is not None and not (1 <= int(port) <= 65535):
        return CheckResult(False, "URL port out of range", "url_malformed")
    host = hostname.lower().rstrip(".")
    allow_loopback = bool(cfg.get("allow_loopback", False))
    allow_private = bool(cfg.get("allow_private", False))
    allow_metadata = bool(cfg.get("allow_metadata", False))
    allow_any = bool(cfg.get("allow_any_host", True))
    allow_hosts = list(cfg.get("allow_hosts") or [])
    deny_hosts = list(cfg.get("deny_hosts") or [])

    # 1. metadata hosts (always denied unless explicitly allowed).
    if host in _METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        if not allow_metadata:
            return CheckResult(False, f"metadata endpoint blocked: {host}", "network_metadata_blocked",
                               details={"host": host})
    # 2. deny list wins.
    if _host_match(host, deny_hosts):
        return CheckResult(False, f"host is on the deny list: {host}", "network_host_denied",
                           details={"host": host})
    # 3. IP literal / obfuscated numeric host.
    ip = _as_ip(host)
    if ip is not None:
        blocked, reason = _ip_is_blocked(ip, allow_loopback=allow_loopback,
                                         allow_private=allow_private,
                                         allow_metadata=allow_metadata)
        if blocked:
            return CheckResult(False, f"URL host is a blocked {reason}: {host}", "network_ssrf_blocked",
                               details={"host": host, "reason": reason})
    else:
        if host == "localhost" or host.endswith(".localhost"):
            if not allow_loopback:
                return CheckResult(False, f"loopback host blocked: {host}", "network_ssrf_blocked",
                                   details={"host": host, "reason": "loopback"})
        if any(host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES) and not allow_private:
            return CheckResult(False, f"internal hostname blocked: {host}", "network_ssrf_blocked",
                               details={"host": host, "reason": "internal_suffix"})
    # 4. allowlist.
    if allow_hosts:
        if not _host_match(host, allow_hosts):
            return CheckResult(False, f"host is not on the network allowlist: {host}",
                               "network_host_not_allowed", details={"host": host})
    elif not allow_any:
        return CheckResult(False, f"network allowlist is empty (fail closed): {host}",
                           "network_host_not_allowed", details={"host": host})
    # 5. caller-supplied DNS answers must also pass the IP rules.
    for raw_ip in resolved_ips or ():
        resolved = _as_ip(str(raw_ip))
        if resolved is None:
            continue
        blocked, reason = _ip_is_blocked(resolved, allow_loopback=allow_loopback,
                                         allow_private=allow_private,
                                         allow_metadata=allow_metadata)
        if blocked:
            return CheckResult(False, f"resolved IP is a blocked {reason}: {raw_ip}",
                               "network_ssrf_blocked", details={"host": host, "resolved": str(raw_ip)})
    return CheckResult(True, "", "url_ok", details={"host": host, "scheme": scheme,
                                                    "port": port, "resolved_ips_checked": list(resolved_ips or ())})


# ---------------------------------------------------------------------------
# Facade
# ---------------------------------------------------------------------------


class Sandbox:
    """Convenience facade binding a workspace + policy config sections."""

    def __init__(self, workspace: str | Path, *, config: Mapping[str, Any] | None = None) -> None:
        self.workspace = normalize_workspace(workspace)
        self.config = dict(config or {})

    @property
    def _paths(self) -> Mapping[str, Any]:
        return self.config.get("paths") or {}

    @property
    def _commands(self) -> Mapping[str, Any]:
        return self.config.get("commands") or {}

    @property
    def _network(self) -> Mapping[str, Any]:
        return self.config.get("network") or {}

    def check_path(self, raw: Any, *, mode: str = "read", extra_roots: Iterable[str | Path] = ()) -> CheckResult:
        deny_key = "deny_read" if mode == "read" else "deny_write"
        extra_key = "extra_read_roots" if mode == "read" else "extra_write_roots"
        roots = list(self._paths.get(extra_key) or []) + list(extra_roots)
        return validate_path(self.workspace, raw, mode=mode,
                             deny=self._paths.get(deny_key) or (), extra_roots=roots)

    def check_command(self, command: Any) -> CheckResult:
        return validate_command(command, config=self._commands, workspace=self.workspace)

    def check_url(self, url: Any, *, resolved_ips: Iterable[str] = ()) -> CheckResult:
        return validate_url(url, config=self._network, resolved_ips=resolved_ips,
                            workspace=self.workspace)

    def scrub_env(self, env: Mapping[str, str] | None = None, **kwargs: Any) -> dict[str, str]:
        return scrub_env(env, **kwargs)

    def os_limits(self) -> dict[str, Any]:
        return os_limits_report()


__all__ = [
    "CheckResult",
    "DEFAULT_COMMAND_PATTERNS",
    "Sandbox",
    "match_glob",
    "normalize_workspace",
    "os_limits_report",
    "resolve_path",
    "safe_subprocess_env",
    "scrub_env",
    "validate_command",
    "validate_path",
    "validate_url",
]
