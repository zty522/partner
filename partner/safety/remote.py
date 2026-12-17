"""Remote-extension guards: host auth, loopback binding, SSRF and egress/exfil.

The remote Partner extension (``partner/web/host_api.py``) must stay loopback
bound behind a host token (or an explicit SSH tunnel that terminates on
loopback).  This module supplies the checks the web/desktop layers can call:

* :func:`validate_bind_host` / :func:`validate_bind_config` -- loopback only by
  default; ``0.0.0.0`` / public binds are rejected unless an operator explicitly
  enables ``remote.allow_non_loopback`` (and even then a warning is reported);
* :func:`verify_host_token` -- token from ``PARTNER_HOST_TOKEN`` or
  ``<workspace>/state/host/token``; missing config -> fail closed (503), wrong
  token -> 401; constant-time comparison;
* :meth:`RemoteGuard.check_url` -- URL scheme/host/SSRF checks (delegates to
  ``sandbox.validate_url``);
* :meth:`RemoteGuard.check_egress` -- no automatic upload of local workspace
  data: destination must be on ``remote.upload_allow_hosts`` (empty = deny),
  payloads are scanned for secrets / private paths / encoded blobs / size, and
  workspace files require ``allow_workspace_upload`` + ``explicit_user_upload``;
* :meth:`RemoteGuard.check_base_url` -- ``PartnerHostClient`` targets must be
  loopback (or an explicitly allow-listed HTTPS remote host).

No network calls are made here; DNS answers can be passed in by the caller
(``resolved_ips``) for rebinding checks.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import policy as _policy
from . import sandbox as _sandbox
from . import secrets as _secrets

TOKEN_ENV = "PARTNER_HOST_TOKEN"
TOKEN_REL = Path("state") / "host" / "token"
_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
_LOOPBACK_RE = re.compile(r"^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$")


@dataclass(frozen=True)
class AuthResult:
    ok: bool
    status: int
    reason: str = ""
    scheme: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "status": self.status, "reason": self.reason, "scheme": self.scheme}


@dataclass(frozen=True)
class BindResult:
    ok: bool
    reason: str
    rule: str
    host: str = ""
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "reason": self.reason, "rule": self.rule,
                "host": self.host, "warning": self.warning}


@dataclass(frozen=True)
class EgressDecision:
    ok: bool
    rule: str
    reason: str
    host: str = ""
    bytes: int = 0
    findings: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "rule": self.rule, "reason": self.reason, "host": self.host,
            "bytes": self.bytes, "findings": list(self.findings),
            "warnings": list(self.warnings),
        }


def is_loopback_host(host: Any) -> bool:
    text = str(host or "").strip().lower()
    if not text:
        return False
    if text in _LOOPBACK_NAMES:
        return True
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if text == "::1":
        return True
    if _LOOPBACK_RE.match(text):
        return True
    try:
        ip = _sandbox._as_ip(text)
        return bool(ip is not None and ip.is_loopback)
    except Exception:  # noqa: BLE001
        return False


def validate_bind_host(host: Any, *, config: Mapping[str, Any] | None = None) -> BindResult:
    """Loopback-only bind check (default deny for non-loopback / wildcard)."""
    remote_cfg = dict((config or {}).get("remote") or {})
    text = str(host if host is not None else "").strip()
    if not text:
        return BindResult(False, "bind host is missing/empty (fail closed)", "bind_host_missing")
    normalized = text.lower()
    if normalized in {"0.0.0.0", "::", "[::]", "*"}:
        return BindResult(False, f"wildcard bind is not allowed: {text}", "bind_wildcard_denied",
                          host=text)
    if is_loopback_host(text):
        allowed = remote_cfg.get("bind_hosts") or ["127.0.0.1", "::1", "localhost"]
        if not any(str(item).lower() == normalized for item in allowed):
            return BindResult(False, f"loopback host not in remote.bind_hosts: {text}",
                              "bind_host_not_allowed", host=text)
        return BindResult(True, "", "bind_loopback_ok", host=text)
    if not bool(remote_cfg.get("allow_non_loopback", False)):
        return BindResult(False,
                          f"non-loopback bind is denied by default: {text}; use an SSH tunnel to loopback",
                          "bind_non_loopback_denied", host=text)
    return BindResult(True, "", "bind_non_loopback_explicit", host=text,
                      warning="non-loopback bind is explicitly enabled; ensure firewall + TLS + host token")


def validate_bind_config(host: Any, port: Any, *, config: Mapping[str, Any] | None = None) -> BindResult:
    result = validate_bind_host(host, config=config)
    if not result.ok:
        return result
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return BindResult(False, f"invalid port: {port!r}", "bind_port_invalid", host=result.host)
    if not (1 <= port_i <= 65535):
        return BindResult(False, f"port out of range: {port_i}", "bind_port_invalid", host=result.host)
    return result


# ---------------------------------------------------------------------------
# Host token authentication
# ---------------------------------------------------------------------------


def token_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / TOKEN_REL


def read_host_token(workspace: str | Path, *, environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return ``(token, source)``; source is ``env`` / ``file`` / ``missing``."""
    env = os.environ if environ is None else environ
    value = str(env.get(TOKEN_ENV) or "").strip()
    if value:
        return value, "env"
    path = token_path(workspace)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return "", "missing"
    return (text, "file") if text else ("", "missing")


def extract_token(headers: Mapping[str, Any] | None) -> tuple[str, str]:
    lowered = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
    auth = lowered.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[len("bearer "):].strip(), "bearer"
    host_token = lowered.get("x-host-token", "").strip()
    if host_token:
        return host_token, "x-host-token"
    return "", ""


def verify_host_token(
    workspace: str | Path,
    headers: Mapping[str, Any] | None,
    *,
    environ: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> AuthResult:
    """Validate host-API credentials; fail closed when the token is unset."""
    remote_cfg = dict((config or {}).get("remote") or {})
    if not bool(remote_cfg.get("require_token", True)):
        # Explicitly disabling token auth is a policy decision; still report it.
        return AuthResult(True, 200, "host token requirement disabled by config", "none")
    expected, source = read_host_token(workspace, environ=environ)
    if not expected:
        return AuthResult(
            False, 503,
            f"host API token is not configured ({TOKEN_ENV} or {TOKEN_REL}); fail closed", "missing",
        )
    presented, scheme = extract_token(headers)
    if not presented:
        return AuthResult(False, 401, "invalid or missing host token", scheme or "none")
    if not hmac.compare_digest(presented, expected):
        return AuthResult(False, 401, "invalid or missing host token", scheme)
    return AuthResult(True, 200, "", scheme)


# ---------------------------------------------------------------------------
# Guard facade
# ---------------------------------------------------------------------------


class RemoteGuard:
    """Workspace-bound remote/egress/SSRF guard."""

    def __init__(self, workspace: str | Path, *, config: Mapping[str, Any] | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.config = dict(config) if config is not None else _policy.load_config(self.workspace)

    @property
    def _remote(self) -> Mapping[str, Any]:
        return self.config.get("remote") or {}

    @property
    def _network(self) -> Mapping[str, Any]:
        return self.config.get("network") or {}

    # -- binding / auth -----------------------------------------------------

    def check_bind(self, host: Any, port: Any = 8765) -> BindResult:
        return validate_bind_config(host, port, config=self.config)

    def verify_request(self, headers: Mapping[str, Any] | None, *,
                       environ: Mapping[str, str] | None = None) -> AuthResult:
        return verify_host_token(self.workspace, headers, environ=environ, config=self.config)

    def token_status(self, *, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        token, source = read_host_token(self.workspace, environ=environ)
        return {"configured": bool(token), "source": source, "path": str(token_path(self.workspace)),
                "env": TOKEN_ENV}

    # -- URL / SSRF ---------------------------------------------------------

    def check_url(self, url: Any, *, resolved_ips: Iterable[str] = ()) -> _sandbox.CheckResult:
        return _sandbox.validate_url(url, config=self._network, resolved_ips=resolved_ips,
                                     workspace=self.workspace)

    def check_base_url(self, base_url: Any) -> _sandbox.CheckResult:
        """Validate a ``PartnerHostClient`` base URL (local loopback or explicit remote)."""
        text = str(base_url if base_url is not None else "").strip()
        if not text:
            return _sandbox.CheckResult(False, "base URL is empty", "base_url_empty")
        try:
            parsed = urllib.parse.urlparse(text)
            host = parsed.hostname or ""
            port = parsed.port
        except ValueError as exc:
            return _sandbox.CheckResult(False, f"base URL cannot be parsed: {exc}", "url_malformed")
        scheme = (parsed.scheme or "").lower()
        if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
            return _sandbox.CheckResult(False, "base URL must not embed credentials",
                                        "network_url_credentials")
        if is_loopback_host(host):
            if scheme not in {"http", "https"}:
                return _sandbox.CheckResult(False, f"loopback base URL scheme not allowed: {scheme!r}",
                                            "network_scheme_denied")
            if port is not None and not (1 <= int(port) <= 65535):
                return _sandbox.CheckResult(False, "port out of range", "url_malformed")
            return _sandbox.CheckResult(True, "", "base_url_loopback_ok",
                                        details={"host": host, "scheme": scheme, "port": port})
        allowed = [str(item) for item in (self._remote.get("allowed_hosts") or [])]
        if not bool(self._remote.get("allow_remote_base_url", False)):
            return _sandbox.CheckResult(
                False,
                f"non-loopback base URL is denied by default: {host or '?'}; use an SSH tunnel to loopback",
                "base_url_non_loopback_denied", details={"host": host})
        if scheme != "https":
            return _sandbox.CheckResult(False, "remote base URL must use https", "network_scheme_denied",
                                        details={"host": host, "scheme": scheme})
        if not allowed or not _sandbox._host_match(host, allowed):
            return _sandbox.CheckResult(False, f"remote base URL host not allow-listed: {host}",
                                        "base_url_host_not_allowed", details={"host": host})
        return _sandbox.CheckResult(True, "", "base_url_remote_ok",
                                    details={"host": host, "scheme": scheme, "port": port})

    # -- egress / exfil -----------------------------------------------------

    def check_egress(
        self,
        payload: Any,
        destination: Any,
        *,
        files: Iterable[str | Path] = (),
        explicit_user_upload: bool = False,
        resolved_ips: Iterable[str] = (),
    ) -> EgressDecision:
        """Guard a data upload / outbound transfer against exfiltration.

        Default posture: no external uploads (``upload_allow_hosts`` empty), never
        auto-upload workspace files, and deny secrets / private paths / encoded
        blobs in the payload.
        """
        remote = self._remote
        text_url = str(destination if destination is not None else "").strip()
        url_check = self.check_url(text_url, resolved_ips=resolved_ips)
        if not url_check.ok:
            return EgressDecision(False, url_check.rule or "egress_url_denied",
                                  url_check.reason, host=str(url_check.details.get("host") or ""))
        host = str(url_check.details.get("host") or "")
        upload_hosts = [str(item) for item in (remote.get("upload_allow_hosts") or [])]
        if not upload_hosts:
            return EgressDecision(False, "egress_host_not_allowed",
                                  f"no upload destinations are allow-listed (fail closed): {host}", host=host)
        if not _sandbox._host_match(host, upload_hosts):
            return EgressDecision(False, "egress_host_not_allowed",
                                  f"upload destination is not allow-listed: {host}", host=host)
        file_list = [str(item) for item in (files or ())]
        if file_list:
            if not bool(remote.get("allow_workspace_upload", False)):
                return EgressDecision(False, "egress_workspace_upload_denied",
                                      "automatic upload of local workspace files is disabled", host=host)
            if not explicit_user_upload:
                return EgressDecision(False, "egress_auto_upload_denied",
                                      "workspace upload requires explicit user action", host=host)
            for raw in file_list:
                resolved = _sandbox.resolve_path(self.workspace, raw)
                if not resolved.ok:
                    return EgressDecision(False, resolved.rule or "egress_file_outside_workspace",
                                          resolved.reason, host=host)
        if isinstance(payload, (bytes, bytearray)):
            payload_bytes = bytes(payload)
            payload_text = payload_bytes.decode("utf-8", errors="replace")
        elif isinstance(payload, str):
            payload_text = payload
            payload_bytes = payload.encode("utf-8", errors="replace")
        elif isinstance(payload, Mapping) or isinstance(payload, (list, tuple)):
            payload_text = json.dumps(payload, ensure_ascii=False, default=str)
            payload_bytes = payload_text.encode("utf-8", errors="replace")
        else:
            payload_text = "" if payload is None else str(payload)
            payload_bytes = payload_text.encode("utf-8", errors="replace")
        max_bytes = int(remote.get("max_egress_bytes") or 262144)
        if len(payload_bytes) > max_bytes:
            return EgressDecision(False, "egress_payload_too_large",
                                  f"payload {len(payload_bytes)} bytes exceeds {max_bytes}",
                                  host=host, bytes=len(payload_bytes))
        findings = _secrets.scan_text(payload_text, workspace=self.workspace)
        high = [item for item in findings if item.severity == "high"]
        private = [item for item in findings if item.kind in {"private_path", "workspace_path"}]
        if high or private:
            rules = sorted({item.rule for item in (high + private)})
            return EgressDecision(
                False, "egress_contains_sensitive_data",
                f"payload contains secret/private data ({', '.join(rules)}); upload refused",
                host=host, bytes=len(payload_bytes),
                findings=[item.to_dict() for item in (high + private)[:20]],
            )
        # Base64 / hex blobs of meaningful size are treated as encoded exfil.
        if re.search(r"[A-Za-z0-9+/]{256,}={0,2}", payload_text) or re.search(r"(?:\\x[0-9a-fA-F]{2}){128,}", payload_text):
            return EgressDecision(False, "egress_encoded_blob",
                                  "payload contains a large encoded blob; upload refused",
                                  host=host, bytes=len(payload_bytes))
        warnings = sorted({item.rule for item in findings})
        return EgressDecision(True, "egress_allowed", "", host=host,
                              bytes=len(payload_bytes), findings=[], warnings=warnings)

    # -- status -------------------------------------------------------------

    def status(self, *, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        remote = self._remote
        token = self.token_status(environ=environ)
        return {
            "host_token": token,
            "bind_hosts": list(remote.get("bind_hosts") or ["127.0.0.1", "::1", "localhost"]),
            "loopback_only": not bool(remote.get("allow_non_loopback", False)),
            "allow_non_loopback": bool(remote.get("allow_non_loopback", False)),
            "require_token": bool(remote.get("require_token", True)),
            "allowed_hosts": list(remote.get("allowed_hosts") or []),
            "allow_remote_base_url": bool(remote.get("allow_remote_base_url", False)),
            "upload_allow_hosts": list(remote.get("upload_allow_hosts") or []),
            "allow_workspace_upload": bool(remote.get("allow_workspace_upload", False)),
            "max_egress_bytes": int(remote.get("max_egress_bytes") or 262144),
            "auto_upload_workspace": False,
            "gaps": [
                "OS-level loopback enforcement is not performed here; the web server must bind the configured host.",
                "SSRF checks use literal hosts and caller-supplied resolved_ips; no DNS pinning is done in this layer.",
            ],
        }


__all__ = [
    "AuthResult",
    "BindResult",
    "EgressDecision",
    "RemoteGuard",
    "TOKEN_ENV",
    "TOKEN_REL",
    "extract_token",
    "is_loopback_host",
    "read_host_token",
    "token_path",
    "validate_bind_config",
    "validate_bind_host",
    "verify_host_token",
]
