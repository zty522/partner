"""Remote Partner extension for the desktop app (explicit, opt-in, loopback-only).

The desktop is *local-first*: the local core always runs and owns the local
workspace.  A remote Partner (for example a GPU server reachable through an SSH
tunnel) is an explicit extension:

* configuration lives in ``<desktop home>/config/remote.json`` and contains
  **no secrets** (only a loopback ``base_url`` and a token-file reference);
* the host token is read from ``PARTNER_REMOTE_HOST_TOKEN``, an explicit
  connect argument, or ``<desktop home>/config/remote.token`` (0600);
* the remote base URL must be loopback (``127.0.0.1`` / ``localhost`` /
  ``[::1]``) because the remote Host API is loopback-only and is reached via an
  SSH tunnel;
* connection state is explicit: ``unconfigured`` -> ``disconnected`` ->
  ``connecting`` -> ``connected`` / ``failed``.  Operations never fall back to
  the local core silently; when not connected they raise a typed
  :class:`RemoteError` with the current state;
* remote caches live under ``<desktop home>/remote/<profile>/`` and the local
  workspace is never written with remote data.

Transport is the existing :class:`partner.host.client.PartnerHostClient`
(capability layer, re-exported by ``partner.web.host_api``; health /
capabilities / submit / job / events) plus a small bounded SSE reader for
``/api/host/jobs/<job_id>/events/stream``.  Desktop code never imports the web
layer (architecture: desktop -> host capability, not desktop -> web).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .paths import DesktopPathError, DesktopPaths, resolve_profile_dir, sanitize_profile_name

REMOTE_SCHEMA = "partner.desktop.remote/v1"
REMOTE_STATUS_SCHEMA = "partner.desktop.remote_status/v1"
REMOTE_CACHE_SCHEMA = "partner.desktop.remote_job/v1"
TOKEN_ENV = "PARTNER_REMOTE_HOST_TOKEN"
DEFAULT_PROFILE = "default"
MAX_TOKEN_LENGTH = 512
MAX_BASE_URL_LENGTH = 512
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
JOB_ID_RE = re.compile(r"^job_[A-Za-z0-9_]+$")
MAX_CACHED_JOBS = 50

STATE_UNCONFIGURED = "unconfigured"
STATE_DISCONNECTED = "disconnected"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_FAILED = "failed"
STATES = (STATE_UNCONFIGURED, STATE_DISCONNECTED, STATE_CONNECTING, STATE_CONNECTED, STATE_FAILED)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RemoteError(RuntimeError):
    """Base error for explicit remote-extension failures."""

    state = STATE_FAILED

    def __init__(self, message: str, *, state: Optional[str] = None,
                 status: int = 0) -> None:
        super().__init__(message)
        if state:
            self.state = state
        self.status = int(status)


class RemoteConfigError(RemoteError):
    state = STATE_UNCONFIGURED
    http_status = 400


class RemoteNotConfiguredError(RemoteError):
    state = STATE_UNCONFIGURED
    http_status = 409


class RemoteConnectionError(RemoteError):
    state = STATE_FAILED
    http_status = 502


class RemoteAuthError(RemoteError):
    state = STATE_FAILED
    http_status = 502


class RemoteOperationError(RemoteError):
    state = STATE_FAILED
    http_status = 502


def validate_remote_base_url(base_url: str) -> str:
    """Validate + normalize an explicit remote base URL (loopback only)."""

    original = str(base_url or "")
    if any(ch in original for ch in ("\n", "\r", "\t", "\x00")):
        raise RemoteConfigError("remote base_url must not contain control characters")
    raw = original.strip()
    if not raw:
        raise RemoteConfigError("remote base_url is required")
    if len(raw) > MAX_BASE_URL_LENGTH:
        raise RemoteConfigError("remote base_url is too long")
    if any(ch in raw for ch in (" ",)):
        raise RemoteConfigError("remote base_url must not contain whitespace")
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError as exc:
        raise RemoteConfigError(f"invalid remote base_url: {exc}") from exc
    if parts.scheme not in ("http", "https"):
        raise RemoteConfigError("remote base_url must use http:// or https://")
    if parts.username or parts.password:
        raise RemoteConfigError("remote base_url must not embed credentials")
    host = (parts.hostname or "").strip().lower()
    if host not in LOOPBACK_HOSTS:
        raise RemoteConfigError(
            "remote base_url must be loopback (127.0.0.1, localhost or [::1]) because "
            "the remote Host API is loopback-only; reach it through an SSH tunnel "
            "such as: ssh -N -L 8766:127.0.0.1:8765 user@remote-host"
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise RemoteConfigError(f"invalid remote base_url port: {exc}") from exc
    if port is not None and not (1 <= int(port) <= 65535):
        raise RemoteConfigError("remote base_url port is out of range")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise RemoteConfigError("remote base_url must be an origin (no path, query or fragment)")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{int(port)}"
    return f"{parts.scheme}://{netloc}"


def _validate_token(token: str, *, label: str = "host token") -> str:
    value = str(token or "").strip()
    if not value:
        return ""
    if len(value) > MAX_TOKEN_LENGTH:
        raise RemoteConfigError(f"{label} is too long")
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise RemoteConfigError(f"{label} must be a single line")
    return value


def _validate_job_id(job_id: str) -> str:
    value = str(job_id or "").strip()
    if not JOB_ID_RE.match(value):
        raise RemoteConfigError("invalid remote job id")
    return value


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_json_atomic(path: Path, payload: Mapping[str, Any], mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:
        path.chmod(mode)
    except OSError:
        pass


def _default_sse_opener(url: str, headers: Mapping[str, str], timeout: float) -> Iterable[str]:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as exc:
        raise ConnectionError(f"remote SSE unreachable: {exc}") from exc
    try:
        return [line.decode("utf-8", errors="replace") for line in response]
    finally:
        response.close()


def parse_sse_lines(lines: Iterable[str], *, max_events: int = 500) -> dict[str, Any]:
    """Parse a bounded Host API SSE stream into events + end marker."""

    events: list[dict[str, Any]] = []
    ended = False
    pending_data: list[str] = []
    pending_id = ""

    def _flush() -> None:
        nonlocal pending_data, pending_id
        if pending_data:
            raw = "\n".join(pending_data)
            try:
                value = json.loads(raw)
            except ValueError:
                value = {"raw": raw[:500]}
            if isinstance(value, dict):
                if pending_id and "seq" not in value:
                    value["seq"] = pending_id
                events.append(value)
        pending_data = []
        pending_id = ""

    for raw_line in lines:
        line = str(raw_line).rstrip("\r\n")
        if line == "":
            _flush()
            if len(events) >= max_events:
                break
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
            _flush()
            if event_name == "end":
                ended = True
                break
            continue
        if line.startswith("id:"):
            pending_id = line[len("id:"):].strip()
            continue
        if line.startswith("data:"):
            pending_data.append(line[len("data:"):].lstrip())
            continue
    _flush()
    return {"events": events[:max_events], "ended": ended, "count": len(events[:max_events])}


class RemoteManager:
    """Explicit remote-extension manager bound to one desktop home."""

    def __init__(
        self,
        home: str | Path,
        *,
        workspace: Optional[str | Path] = None,
        environ: Optional[Mapping[str, str]] = None,
        client_factory: Optional[Callable[..., Any]] = None,
        sse_opener: Optional[Callable[[str, Mapping[str, str], float], Iterable[str]]] = None,
        timeout: float = 30.0,
    ) -> None:
        self.paths = DesktopPaths.from_env(home=str(home), workspace=str(workspace) if workspace else None,
                                           environ=environ)
        self.home = self.paths.home
        self.config_path = self.paths.remote_config
        self.token_file = self.paths.remote_token_file
        self.remote_root = self.paths.remote_dir
        self._environ = environ
        self._client_factory = client_factory
        self._sse_opener = sse_opener or _default_sse_opener
        self.timeout = float(timeout)
        self._connection: Optional[dict[str, Any]] = None
        self._state = STATE_UNCONFIGURED
        self._last_error = ""
        self._last_checked_at = ""
        self._connect_base_url = ""
        self._connect_profile = ""
        self._token_override = ""

    # -- config helpers ----------------------------------------------------
    def _env(self, key: str, default: str = "") -> str:
        env = os.environ if self._environ is None else self._environ
        return str(env.get(key) or default)

    def load_config(self) -> dict[str, Any]:
        raw = _read_json(self.config_path)
        profiles = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
        clean: dict[str, Any] = {}
        for key, value in profiles.items():
            try:
                name = sanitize_profile_name(key)
            except DesktopPathError:
                continue
            if not isinstance(value, dict):
                continue
            clean[name] = {
                "name": name,
                "base_url": str(value.get("base_url") or ""),
                "label": str(value.get("label") or "")[:80],
                "token_file": "remote.token",
                "updated_at": str(value.get("updated_at") or ""),
            }
        active = str(raw.get("active_profile") or "").strip().lower()
        if active not in clean:
            active = next(iter(clean), "")
        return {"schema": REMOTE_SCHEMA, "active_profile": active, "profiles": clean}

    def save_profile(
        self,
        base_url: str,
        *,
        profile: str = DEFAULT_PROFILE,
        label: str = "",
        token: str = "",
        remember_token: bool = False,
    ) -> dict[str, Any]:
        """Persist a verified non-secret profile; optionally store the token 0600."""

        name = sanitize_profile_name(profile)
        normalized = validate_remote_base_url(base_url)
        config = self.load_config()
        config["schema"] = REMOTE_SCHEMA
        config["profiles"][name] = {
            "name": name,
            "base_url": normalized,
            "label": str(label or "").strip()[:80],
            "token_file": "remote.token",
            "updated_at": _now_iso(),
        }
        config["active_profile"] = name
        _write_json_atomic(self.config_path, config)
        if remember_token:
            cleaned = _validate_token(token)
            if cleaned:
                self._store_token(cleaned)
        if self._state != STATE_CONNECTING:
            self._state = STATE_DISCONNECTED
            self._last_error = ""
            if self._connection and self._connection.get("base_url") != normalized:
                self._connection = None
                self._connect_base_url = ""
        return dict(config["profiles"][name])

    def _store_token(self, token: str) -> None:
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_file.with_name(f".{self.token_file.name}.{os.getpid()}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token + "\n")
            os.replace(tmp, self.token_file)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass

    def resolve_token(self, explicit: str = "", *, profile: str = "") -> str:
        """Resolve host token: explicit > in-memory override > env > token file."""

        value = _validate_token(explicit)
        if value:
            return value
        if self._token_override:
            return self._token_override
        env_value = _validate_token(self._env(TOKEN_ENV))
        if env_value:
            return env_value
        try:
            file_value = _validate_token(self.token_file.read_text(encoding="utf-8"))
        except (OSError, RemoteConfigError):
            file_value = ""
        return file_value

    def _safe_token(self) -> str:
        try:
            return self.resolve_token()
        except RemoteConfigError:
            return ""

    def forget_token(self) -> bool:
        self._token_override = ""
        try:
            self.token_file.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return False

    # -- status ------------------------------------------------------------
    def _active_profile(self, config: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        config = config if config is not None else self.load_config()
        name = str(config.get("active_profile") or "")
        return dict((config.get("profiles") or {}).get(name) or {})

    def _cache_dir(self, profile: str) -> Path:
        return resolve_profile_dir(self.remote_root, profile)

    def _derived_state(self) -> str:
        """Derive the explicit state from config + live connection + last failure."""

        config = self.load_config()
        profile = self._active_profile(config)
        base_url = str(profile.get("base_url") or "")
        if not base_url:
            return STATE_UNCONFIGURED
        if self._connection and self._connect_base_url == base_url:
            return STATE_CONNECTED
        if self._state == STATE_FAILED and self._connect_base_url == base_url:
            return STATE_FAILED
        if self._state == STATE_CONNECTING:
            return STATE_CONNECTING
        return STATE_DISCONNECTED

    def status(self) -> dict[str, Any]:
        """Explicit state snapshot; performs no network I/O and no auto-connect."""

        config = self.load_config()
        profile = self._active_profile(config)
        configured = bool(profile.get("base_url"))
        state = self._derived_state()
        base_url = str(profile.get("base_url") or "")
        if state == STATE_CONNECTED and self._connection:
            base_url = self._connection.get("base_url", base_url)
        messages = {
            STATE_UNCONFIGURED: (
                "remote Partner is not configured; the local core is running normally. "
                "Configure a loopback target (SSH tunnel) to enable the remote extension."
            ),
            STATE_DISCONNECTED: (
                "remote Partner is configured but not connected; connect explicitly when needed."
            ),
            STATE_CONNECTING: "connecting to remote Partner...",
            STATE_CONNECTED: "connected to remote Partner (explicit connection).",
            STATE_FAILED: (
                "remote Partner connection failed"
                + (f": {self._last_error}" if self._last_error else "")
                + "; the local core is unaffected and no local fallback was used."
            ),
        }
        connection = self._connection if state == STATE_CONNECTED else None
        cache_dir = ""
        try:
            cache_dir = str(self._cache_dir(str(profile.get("name") or DEFAULT_PROFILE))) if configured else ""
        except DesktopPathError:
            cache_dir = ""
        return {
            "schema": REMOTE_STATUS_SCHEMA,
            "state": state,
            "configured": configured,
            "profile": str(profile.get("name") or ""),
            "label": str(profile.get("label") or ""),
            "base_url": base_url,
            "loopback_only": True,
            "separate_workspace": True,
            "cache_dir": cache_dir,
            "local_workspace": str(self.paths.workspace),
            "connected_at": str((connection or {}).get("connected_at") or ""),
            "last_checked_at": self._last_checked_at,
            "last_error": self._last_error if state == STATE_FAILED else "",
            "health": dict((connection or {}).get("health") or {}) or None,
            "capabilities": dict((connection or {}).get("capabilities") or {}) or None,
            "remote_workspace": str((connection or {}).get("remote_workspace") or ""),
            "token_configured": bool(self._safe_token()),
            "message": messages.get(state, state),
        }

    # -- connect / disconnect ---------------------------------------------
    def _client(self, base_url: str, token: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(base_url, token, self.timeout)
        from partner.host.client import PartnerHostClient

        return PartnerHostClient(base_url, token=token, timeout=self.timeout)

    def _reset_to(self, state: str, error: str = "") -> None:
        self._state = state
        self._last_error = error
        self._last_checked_at = _now_iso()
        if state != STATE_CONNECTED:
            self._connection = None

    def connect(
        self,
        *,
        base_url: str = "",
        profile: str = "",
        token: str = "",
        remember_token: bool = False,
        label: str = "",
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Explicitly configure (optional) + connect; raises typed errors."""

        config = self.load_config()
        name = sanitize_profile_name(profile or config.get("active_profile") or DEFAULT_PROFILE)
        target = str(base_url or "").strip()
        if target:
            self._state = STATE_CONNECTING
            self._last_error = ""
            try:
                saved = self.save_profile(
                    target, profile=name, label=label or "", token=token,
                    remember_token=remember_token,
                )
            except RemoteConfigError as exc:
                self._reset_to(STATE_UNCONFIGURED, str(exc))
                raise
            target = str(saved.get("base_url") or "")
        else:
            entry = (config.get("profiles") or {}).get(name)
            if not entry or not entry.get("base_url"):
                self._reset_to(STATE_UNCONFIGURED, "remote base_url is not configured")
                raise RemoteNotConfiguredError(
                    "remote Partner is not configured; supply base_url (explicit connect) "
                    "or set config/remote.json first"
                )
            target = str(entry.get("base_url") or "")
        try:
            target = validate_remote_base_url(target)
        except RemoteConfigError as exc:
            self._reset_to(STATE_UNCONFIGURED, str(exc))
            raise

        cleaned_token = _validate_token(token)
        if remember_token and cleaned_token:
            self._store_token(cleaned_token)
        resolved_token = self.resolve_token(cleaned_token)
        if cleaned_token:
            self._token_override = cleaned_token

        self._state = STATE_CONNECTING
        self._last_error = ""
        self._last_checked_at = _now_iso()
        self._connect_base_url = target
        self._connect_profile = name
        effective_timeout = float(timeout if timeout is not None else self.timeout)
        client = self._client(target, resolved_token)
        try:
            health = client.health()
            self._check_response(health, operation="health")
            capabilities = client.capabilities()
            self._check_response(capabilities, operation="capabilities")
        except RemoteError as exc:
            if exc.state == STATE_FAILED:
                self._reset_to(STATE_FAILED, str(exc))
            raise
        except ConnectionError as exc:
            self._reset_to(STATE_FAILED, f"unreachable: {exc}")
            raise RemoteConnectionError(
                f"remote Partner unreachable at {target}; check the SSH tunnel "
                f"(ssh -N -L 8766:127.0.0.1:8765 user@remote-host): {exc}",
                state=STATE_FAILED,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - surfaced explicitly
            self._reset_to(STATE_FAILED, f"{type(exc).__name__}: {exc}")
            raise RemoteConnectionError(
                f"remote Partner connection failed: {type(exc).__name__}: {exc}",
                state=STATE_FAILED,
            ) from exc

        capabilities_dict = dict(capabilities) if isinstance(capabilities, dict) else {}
        remote_workspace = str(capabilities_dict.get("workspace") or "")
        self._connect_base_url = target
        self._connect_profile = name
        self._connection = {
            "profile": name,
            "base_url": target,
            "state": STATE_CONNECTED,
            "connected_at": _now_iso(),
            "health": dict(health) if isinstance(health, dict) else {},
            "capabilities": capabilities_dict,
            "remote_workspace": remote_workspace,
        }
        self._state = STATE_CONNECTED
        self._last_error = ""
        self._last_checked_at = _now_iso()
        # Create only the separate remote cache root on the local side.
        self._cache_dir(name).mkdir(parents=True, exist_ok=True)
        return self.status()

    def _check_response(self, body: Any, *, operation: str) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise RemoteOperationError(f"remote {operation} returned a non-JSON response")
        status = body.get("_status")
        if status:
            code = int(status)
            detail = str(body.get("error") or "")
            if code in (401, 403):
                raise RemoteAuthError(
                    f"remote host rejected the host token during {operation} (HTTP {code}); "
                    "check PARTNER_REMOTE_HOST_TOKEN / config/remote.token (do not reuse "
                    "the local workspace token)",
                    status=code,
                )
            if code == 503:
                raise RemoteAuthError(
                    "remote host has no host token configured (HTTP 503); run "
                    "`python -m partner.web.host_api --init-token --workspace <remote-ws>` "
                    "(or `python -m partner.host.tokens`) on the remote host",
                    status=code,
                )
            if code == 404:
                raise RemoteOperationError(
                    f"remote {operation} target not found (HTTP 404)", status=code
                )
            raise RemoteOperationError(
                f"remote {operation} failed (HTTP {code}): {detail[:240]}", status=code
            )
        if body.get("ok") is False:
            raise RemoteOperationError(
                f"remote {operation} failed: {str(body.get('error') or 'unknown error')[:240]}"
            )
        return body

    def disconnect(self, *, forget_token: bool = False) -> dict[str, Any]:
        config = self.load_config()
        profile = self._active_profile(config)
        self._connection = None
        self._connect_base_url = ""
        self._connect_profile = ""
        self._token_override = ""
        if forget_token:
            self.forget_token()
        self._state = STATE_DISCONNECTED if profile.get("base_url") else STATE_UNCONFIGURED
        self._last_error = ""
        self._last_checked_at = _now_iso()
        return self.status()

    def refresh(self) -> dict[str, Any]:
        """Re-check health/capabilities of the current connection (explicit)."""

        if not self._connection or self._derived_state() != STATE_CONNECTED:
            raise RemoteConnectionError(
                "remote Partner is not connected; call connect first",
                state=self._derived_state() or STATE_DISCONNECTED,
            )
        target = str(self._connection.get("base_url") or "")
        token = self.resolve_token()
        client = self._client(target, token)
        try:
            health = client.health()
            self._check_response(health, operation="health")
            capabilities = client.capabilities()
            self._check_response(capabilities, operation="capabilities")
        except RemoteError:
            raise
        except ConnectionError as exc:
            self._reset_to(STATE_FAILED, f"unreachable: {exc}")
            raise RemoteConnectionError(f"remote Partner unreachable: {exc}", state=STATE_FAILED) from exc
        self._connection.update({
            "health": dict(health),
            "capabilities": dict(capabilities),
            "remote_workspace": str((capabilities or {}).get("workspace") or ""),
            "connected_at": self._connection.get("connected_at") or _now_iso(),
        })
        self._last_error = ""
        self._last_checked_at = _now_iso()
        return self.status()

    def require_connected(self) -> dict[str, Any]:
        """Return the live connection or raise an explicit, non-fallback error."""

        state = self._derived_state()
        if state == STATE_UNCONFIGURED:
            raise RemoteNotConfiguredError(
                "remote Partner is not configured; the local core is running normally "
                "and was not used as a fallback"
            )
        if state != STATE_CONNECTED or not self._connection:
            detail = f": {self._last_error}" if self._last_error else ""
            raise RemoteConnectionError(
                f"remote Partner is not connected (state={state}{detail}); "
                "connect explicitly first; no local fallback was used",
                state=state or STATE_DISCONNECTED,
            )
        return self._connection

    def _run_operation(self, operation: str, call: Callable[[Any], Any]) -> dict[str, Any]:
        self.require_connected()
        connection = self._connection or {}
        target = str(connection.get("base_url") or "")
        token = self.resolve_token()
        client = self._client(target, token)
        try:
            body = call(client)
        except RemoteError:
            raise
        except ConnectionError as exc:
            self._reset_to(STATE_FAILED, f"unreachable during {operation}: {exc}")
            raise RemoteConnectionError(
                f"remote Partner unreachable during {operation}: {exc}; no local fallback was used",
                state=STATE_FAILED,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - explicit remote error
            self._reset_to(STATE_FAILED, f"{type(exc).__name__} during {operation}: {exc}")
            raise RemoteOperationError(
                f"remote {operation} failed: {type(exc).__name__}: {exc}", state=STATE_FAILED
            ) from exc
        try:
            checked = self._check_response(body, operation=operation)
        except RemoteError as exc:
            if exc.state == STATE_FAILED and isinstance(exc, (RemoteAuthError, RemoteOperationError)):
                self._reset_to(STATE_FAILED, str(exc))
            raise
        self._last_checked_at = _now_iso()
        return checked

    # -- remote operations (explicit, typed errors; never local fallback) --
    def submit(self, message: str, *, mode: str = "project_iteration",
               client: str = "partner-desktop") -> dict[str, Any]:
        text = str(message or "").strip()
        if not text:
            raise RemoteConfigError("message is required")
        body = self._run_operation(
            "submit", lambda c: c.submit_job(text, mode=mode, client=client)
        )
        job_id = str(body.get("job_id") or "")
        if job_id and JOB_ID_RE.match(job_id):
            try:
                self._cache_job(job_id, {"kind": "submitted", "response": body})
            except (DesktopPathError, OSError):
                pass
        return body

    def job(self, job_id: str) -> dict[str, Any]:
        safe_id = _validate_job_id(job_id)
        body = self._run_operation("job", lambda c: c.job(safe_id))
        try:
            self._cache_job(safe_id, {"kind": "job", "response": body})
        except (DesktopPathError, OSError):
            pass
        return body

    def events(self, job_id: str, *, since_seq: int = 0, limit: int = 200) -> dict[str, Any]:
        safe_id = _validate_job_id(job_id)
        try:
            since = max(0, int(since_seq))
            bounded = max(1, min(int(limit), 500))
        except (TypeError, ValueError) as exc:
            raise RemoteConfigError("since_seq/limit must be integers") from exc
        body = self._run_operation(
            "events", lambda c: c.events(safe_id, since_seq=since, limit=bounded)
        )
        return body

    def stream_events(self, job_id: str, *, since_seq: int = 0,
                      max_events: int = 500, timeout: Optional[float] = None) -> dict[str, Any]:
        """Bounded SSE replay through the existing Host API stream endpoint."""

        safe_id = _validate_job_id(job_id)
        self.require_connected()
        size = max(1, min(int(max_events), 500))
        connection = self._connection or {}
        target = str(connection.get("base_url") or "")
        token = self.resolve_token()
        headers: dict[str, str] = {"Accept": "text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"{target}/api/host/jobs/{safe_id}/events/stream"
        effective_timeout = float(timeout if timeout is not None else self.timeout)
        try:
            lines = self._sse_opener(url, headers, effective_timeout)
            parsed = parse_sse_lines(lines, max_events=size)
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            self._reset_to(STATE_FAILED, f"remote SSE HTTP {code}")
            if code in (401, 403):
                raise RemoteAuthError(
                    f"remote host rejected the host token on SSE (HTTP {code})", status=code
                ) from exc
            if code == 503:
                raise RemoteAuthError("remote host token is not configured (HTTP 503)", status=503) from exc
            if code == 404:
                raise RemoteOperationError("remote job not found (HTTP 404)", status=404) from exc
            raise RemoteOperationError(f"remote SSE failed (HTTP {code})", status=code) from exc
        except ConnectionError as exc:
            self._reset_to(STATE_FAILED, f"unreachable during SSE: {exc}")
            raise RemoteConnectionError(
                f"remote Partner unreachable during event stream: {exc}", state=STATE_FAILED
            ) from exc
        except RemoteError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._reset_to(STATE_FAILED, f"{type(exc).__name__} during SSE: {exc}")
            raise RemoteOperationError(
                f"remote event stream failed: {type(exc).__name__}: {exc}", state=STATE_FAILED
            ) from exc
        self._last_checked_at = _now_iso()
        return {**parsed, "job_id": safe_id, "max_events": size}

    def _cache_job(self, job_id: str, payload: Mapping[str, Any]) -> None:
        profile = self._connect_profile or str(self._active_profile().get("name") or DEFAULT_PROFILE)
        cache_dir = self._cache_dir(profile) / "jobs"
        cache_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": REMOTE_CACHE_SCHEMA,
            "job_id": job_id,
            "profile": profile,
            "base_url": self._connect_base_url,
            "cached_at": _now_iso(),
            "remote_workspace": str((self._connection or {}).get("remote_workspace") or ""),
            **dict(payload),
        }
        _write_json_atomic(cache_dir / f"{job_id}.json", record)
        self._prune_cache(cache_dir)

    @staticmethod
    def _prune_cache(cache_dir: Path) -> None:
        try:
            files = sorted(cache_dir.glob("job_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return
        for stale in files[MAX_CACHED_JOBS:]:
            try:
                stale.unlink()
            except OSError:
                pass

    def cache_files(self, profile: str = "") -> list[str]:
        name = sanitize_profile_name(profile or self._connect_profile or DEFAULT_PROFILE)
        root = self._cache_dir(name)
        try:
            return sorted(str(p) for p in root.rglob("*.json"))
        except OSError:
            return []


# One manager per desktop home inside the web process so an explicit connect
# survives subsequent status requests.  Tests can reset via the helper below.
_MANAGERS: dict[str, RemoteManager] = {}


def get_remote_manager(home: str | Path, **kwargs: Any) -> RemoteManager:
    key = str(Path(home).expanduser().resolve())
    manager = _MANAGERS.get(key)
    if manager is None:
        manager = RemoteManager(home, **kwargs)
        _MANAGERS[key] = manager
    return manager


def reset_remote_managers() -> None:
    _MANAGERS.clear()


__all__ = [
    "DEFAULT_PROFILE",
    "LOOPBACK_HOSTS",
    "REMOTE_SCHEMA",
    "RemoteAuthError",
    "RemoteConfigError",
    "RemoteConnectionError",
    "RemoteError",
    "RemoteManager",
    "RemoteNotConfiguredError",
    "RemoteOperationError",
    "STATE_CONNECTED",
    "STATE_CONNECTING",
    "STATE_DISCONNECTED",
    "STATE_FAILED",
    "STATE_UNCONFIGURED",
    "TOKEN_ENV",
    "get_remote_manager",
    "parse_sse_lines",
    "reset_remote_managers",
    "validate_remote_base_url",
]
