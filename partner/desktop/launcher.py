"""Desktop core launcher: local-first web + executor lifecycle + PartnerApp protocol.

The desktop app does not introduce a second runtime.  It starts the *existing*
Partner web process (``scripts/runtime/run_partner_web.py``) and executor
process (``scripts/runtime/run_executor.py``) with the same environment and
entry points as ``scripts/runtime/partner_start.sh`` — but per-process and
per-workspace, so the desktop launcher never calls the global ``pkill``-based
stop script and never touches a colleague's/production workspace.  On Windows
the same Python entry points are used with the bundled runtime; there is no
bash dependency.

Lifecycle / PartnerApp contract:

* Launcher-managed (works out-of-the-box with the existing ``PartnerApp.exe``):
  shortcut/``launch.cmd`` runs ``pythonw -m partner.desktop.launcher --app-exe
  PartnerApp.exe --exit-with-app``; the launcher starts the local core, waits
  for ``/healthz``, writes ``<desktop home>/run/ready.json``, then starts
  ``PartnerApp.exe`` with the documented env (and, in ``args`` protocol mode,
  ``--url``/``--ready-file``/``--workspace``).  Existing PartnerApp keeps
  loading the default ``http://127.0.0.1:8765/``.
* PartnerApp-managed (recommended partner-win change): PartnerApp starts the
  launcher as a child, polls the ready file until ``status == "ready"`` (or
  ``"failed"``), then navigates WebView2 to the ready file's ``url``; on close
  it writes ``run/stop.request`` or runs ``--stop``.

Ready file states: ``starting`` -> ``ready`` -> (``failed`` | ``stopped``).
All failures are explicit: the ready file records ``status="failed"`` with a
bounded, secret-free ``error`` and the launcher exits with a documented code.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .first_run import check_first_run, init_first_run, summary as first_run_summary
from .paths import DesktopPathError, DesktopPaths

LAUNCHER_SCHEMA = "partner.desktop.launch_plan/v1"
READY_SCHEMA = "partner.desktop.ready/v1"
LAUNCH_CONTRACT_SCHEMA = "partner.desktop.launch_contract/v1"
LAUNCHER_VERSION = "1"
PROTOCOL_VERSION = 1
LAUNCH_PLAN_SCHEMA = LAUNCHER_SCHEMA
DEFAULT_PORT = 8765
DEFAULT_HEALTH_TIMEOUT = 45.0
DEFAULT_POLL_INTERVAL = 0.5
DEFAULT_EXECUTOR_GRACE = 1.0
DEFAULT_STOP_TIMEOUT = 10.0

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PORT_IN_USE = 3
EXIT_CORE_FAILED = 4
EXIT_APP_FAILED = 5
EXIT_USAGE = 64

CLEARED_CHILD_ENV = (
    "PARTNER_OLLAMA_BASE_URL",
    "PARTNER_OLLAMA_MODEL",
    "PARTNER_OLLAMA_TIMEOUT",
    "PARTNER_OLLAMA_COGNITIVE_MODEL",
    "PARTNER_OLLAMA_ENABLE_THINKING",
)
APP_ENV_KEYS = (
    "PARTNER_DESKTOP_URL",
    "PARTNER_DESKTOP_HEALTH_URL",
    "PARTNER_DESKTOP_READY_FILE",
    "PARTNER_DESKTOP_WORKSPACE",
    "PARTNER_DESKTOP_HOME",
    "PARTNER_DESKTOP_LOG_DIR",
    "PARTNER_DESKTOP_MODE",
    "PARTNER_DESKTOP_PROTOCOL",
    "PARTNER_DESKTOP_APP_PROTOCOL",
)


class DesktopLaunchError(RuntimeError):
    """Base class for launch failures."""


class UnsupportedModeError(DesktopLaunchError):
    pass


class PortInUseError(DesktopLaunchError):
    pass


class CoreStartError(DesktopLaunchError):
    pass


class AppLaunchError(DesktopLaunchError):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_repo_root() -> Path:
    """Locate the Partner code root (``partner/desktop/launcher.py`` -> root)."""

    env_root = str(os.environ.get("PARTNER_ROOT") or "").strip()
    candidates = []
    if env_root:
        candidates.append(Path(env_root).expanduser())
    candidates.append(Path(__file__).resolve().parents[2])
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (resolved / "scripts" / "runtime" / "run_partner_web.py").is_file():
            return resolved
    return Path(__file__).resolve().parents[2]


def _python_executable() -> str:
    override = str(os.environ.get("PARTNER_DESKTOP_PYTHON") or os.environ.get("PARTNER_PYTHON") or "").strip()
    if override:
        return override
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.is_file():
            return str(console)
    return str(exe)


def _resolve_port(port: Optional[int], environ: Mapping[str, str]) -> int:
    raw: Any = port
    if raw is None or raw == "":
        raw = environ.get("PARTNER_DESKTOP_PORT") or environ.get("PARTNER_PORT") or DEFAULT_PORT
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise DesktopLaunchError(f"invalid desktop port: {raw!r}") from exc
    if not (1 <= value <= 65535):
        raise DesktopLaunchError(f"desktop port out of range: {value}")
    return value


def validate_loopback_host(host: str) -> str:
    raw = str(host or "127.0.0.1").strip().lower()
    if raw == "localhost":
        raw = "127.0.0.1"
    if raw not in ("127.0.0.1", "::1"):
        raise DesktopLaunchError(
            f"desktop core only binds to loopback (127.0.0.1 / ::1); got {host!r}"
        )
    return raw


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


@dataclass(frozen=True)
class SpawnSpec:
    """One child process the launcher may spawn (env shown is overrides only)."""

    name: str
    argv: tuple[str, ...]
    cwd: str
    env_overrides: dict[str, str] = field(default_factory=dict)
    log_file: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "log_file": self.log_file,
            "env_overrides": dict(self.env_overrides),
        }


@dataclass
class LaunchPlan:
    root: str
    workspace: str
    desktop_home: str
    log_dir: str
    run_dir: str
    ready_file: str
    url: str
    health_url: str
    host: str
    port: int
    mode: str
    engine: str
    equivalent_start_script: str
    health_timeout: float
    commands: tuple[SpawnSpec, ...]
    app_command: Optional[SpawnSpec]
    app_protocol: str
    first_run: dict[str, Any]
    env_policy: dict[str, Any]
    schema: str = LAUNCHER_SCHEMA
    protocol_version: int = PROTOCOL_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "protocol_version": self.protocol_version,
            "mode": self.mode,
            "engine": self.engine,
            "equivalent_start_script": self.equivalent_start_script,
            "root": self.root,
            "workspace": self.workspace,
            "desktop_home": self.desktop_home,
            "log_dir": self.log_dir,
            "run_dir": self.run_dir,
            "ready_file": self.ready_file,
            "url": self.url,
            "health_url": self.health_url,
            "host": self.host,
            "port": self.port,
            "health_timeout": self.health_timeout,
            "commands": [spec.to_dict() for spec in self.commands],
            "app_command": self.app_command.to_dict() if self.app_command else None,
            "app_protocol": self.app_protocol,
            "first_run": self.first_run,
            "env_policy": self.env_policy,
        }


def _common_env_overrides(paths: DesktopPaths, root: Path, host: str, port: int) -> dict[str, str]:
    return {
        "PARTNER_ROOT": str(root),
        "PARTNER_WORKSPACE": str(paths.workspace),
        "PARTNER_DESKTOP_HOME": str(paths.home),
        "PARTNER_WEB_HOST": host,
        "PARTNER_WEB_PORT": str(port),
        "PARTNER_PORT": str(port),
        "PARTNER_AUTO_LAB_RUNTIME": "1",
        "PYTHONPATH": str(root),
        "PYTHONUNBUFFERED": "1",
    }


def _app_env_overrides(paths: DesktopPaths, plan_url: str, health_url: str,
                       app_protocol: str) -> dict[str, str]:
    return {
        "PARTNER_DESKTOP_URL": plan_url,
        "PARTNER_DESKTOP_HEALTH_URL": health_url,
        "PARTNER_DESKTOP_READY_FILE": str(paths.ready_file),
        "PARTNER_DESKTOP_WORKSPACE": str(paths.workspace),
        "PARTNER_DESKTOP_HOME": str(paths.home),
        "PARTNER_DESKTOP_LOG_DIR": str(paths.log_dir),
        "PARTNER_DESKTOP_MODE": "local",
        "PARTNER_DESKTOP_PROTOCOL": str(PROTOCOL_VERSION),
        "PARTNER_DESKTOP_APP_PROTOCOL": app_protocol,
    }


def plan_launch(
    *,
    root: Optional[str | Path] = None,
    home: Optional[str | Path] = None,
    workspace: Optional[str | Path] = None,
    port: Optional[int] = None,
    host: str = "127.0.0.1",
    mode: str = "local",
    app_exe: Optional[str] = None,
    app_protocol: str = "env",
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    environ: Optional[Mapping[str, str]] = None,
    check: bool = True,
) -> LaunchPlan:
    """Build a side-effect-free launch plan (no directories, no processes)."""

    env = os.environ if environ is None else environ
    mode_value = str(mode or "local").strip().lower()
    if mode_value == "remote":
        raise UnsupportedModeError(
            "remote-only desktop launch is not supported in v1: the desktop always "
            "starts the local core (local-first). Use the remote extension explicitly "
            "after launch via /api/desktop/remote/connect."
        )
    if mode_value != "local":
        raise UnsupportedModeError(f"unsupported desktop mode: {mode!r} (only 'local')")

    host_value = validate_loopback_host(host)
    port_value = _resolve_port(port, env)
    paths = DesktopPaths.from_env(home=str(home) if home else None,
                                  workspace=str(workspace) if workspace else None,
                                  environ=env)
    root_path = Path(root).expanduser().resolve() if root else find_repo_root()
    web_script = root_path / "scripts" / "runtime" / "run_partner_web.py"
    executor_script = root_path / "scripts" / "runtime" / "run_executor.py"
    start_script = root_path / "scripts" / "runtime" / "partner_start.sh"
    missing = [str(p) for p in (web_script, executor_script) if not p.is_file()]
    if missing:
        raise DesktopLaunchError(
            "Partner core entrypoints are missing under " + str(root_path) + ": "
            + ", ".join(missing)
        )
    python_exe = _python_executable()
    base_overrides = _common_env_overrides(paths, root_path, host_value, port_value)
    url = f"http://{_url_host(host_value)}:{port_value}/"
    health_url = f"http://{_url_host(host_value)}:{port_value}/healthz"

    commands = (
        SpawnSpec(
            name="web",
            argv=(
                python_exe,
                str(web_script),
                "--workspace", str(paths.workspace),
                "--host", host_value,
                "--port", str(port_value),
            ),
            cwd=str(root_path),
            env_overrides=dict(base_overrides),
            log_file=str(paths.web_log),
        ),
        SpawnSpec(
            name="executor",
            argv=(
                python_exe,
                str(executor_script),
                "--workspace", str(paths.workspace),
            ),
            cwd=str(root_path),
            env_overrides=dict(base_overrides),
            log_file=str(paths.executor_log),
        ),
    )

    app_command: Optional[SpawnSpec] = None
    protocol_value = str(app_protocol or "env").strip().lower()
    if app_exe:
        if protocol_value not in ("env", "args"):
            raise DesktopLaunchError(f"invalid app protocol: {app_protocol!r} (env|args)")
        app_path = Path(app_exe).expanduser()
        if not app_path.is_absolute():
            app_path = Path.cwd() / app_path
        app_path = app_path.resolve()
        if not app_path.is_file():
            raise AppLaunchError(f"PartnerApp executable not found: {app_path}")
        if protocol_value == "env" and port_value != DEFAULT_PORT:
            raise DesktopLaunchError(
                "existing PartnerApp (env protocol) loads the fixed default URL "
                f"http://127.0.0.1:{DEFAULT_PORT}/; use port {DEFAULT_PORT} or "
                "--app-protocol args with a PartnerApp build that accepts --url"
            )
        app_env = dict(base_overrides)
        app_env.update(_app_env_overrides(paths, url, health_url, protocol_value))
        if protocol_value == "args":
            app_argv: tuple[str, ...] = (
                str(app_path),
                "--url", url,
                "--ready-file", str(paths.ready_file),
                "--workspace", str(paths.workspace),
                "--mode", "local",
            )
        else:
            app_argv = (str(app_path),)
        app_command = SpawnSpec(
            name="app",
            argv=app_argv,
            cwd=str(app_path.parent),
            env_overrides=app_env,
            log_file="",
        )

    first_run_payload: dict[str, Any] = {}
    if check:
        report = check_first_run(paths.workspace, home=paths.home)
        first_run_payload = {
            "complete": bool(report["complete"]),
            "blockers": list(report["blockers"]),
            "warnings": list(report["warnings"]),
            "summary": first_run_summary(report),
            "next_actions": [str(item.get("id") or "") for item in report.get("next_actions") or []],
        }

    return LaunchPlan(
        root=str(root_path),
        workspace=str(paths.workspace),
        desktop_home=str(paths.home),
        log_dir=str(paths.log_dir),
        run_dir=str(paths.run_dir),
        ready_file=str(paths.ready_file),
        url=url,
        health_url=health_url,
        host=host_value,
        port=port_value,
        mode="local",
        engine="direct",
        equivalent_start_script=str(start_script),
        health_timeout=float(health_timeout),
        commands=commands,
        app_command=app_command,
        app_protocol=protocol_value,
        first_run=first_run_payload,
        env_policy={
            "inherits_environment": True,
            "cleared_keys": list(CLEARED_CHILD_ENV),
            "overrides": sorted(base_overrides.keys()),
        },
    )


def desktop_launch_contract() -> dict[str, Any]:
    """Machine-readable protocol for PartnerApp / desktop UI integration."""

    return {
        "schema": LAUNCH_CONTRACT_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "app": "existing C# PartnerApp.exe (WinForms + WebView2); no new shell",
        "local_first": True,
        "remote_extension": "explicit opt-in via /api/desktop/remote/connect; never auto-connects",
        "url": {
            "default": f"http://127.0.0.1:{DEFAULT_PORT}/",
            "health": "/healthz",
            "loopback_only": True,
        },
        "ready_file": {
            "path": "<desktop home>/run/ready.json",
            "windows": "%LOCALAPPDATA%\\Partner\\run\\ready.json",
            "schema": READY_SCHEMA,
            "statuses": ["starting", "ready", "failed", "stopped"],
            "poll_until": ["ready", "failed"],
            "poll_interval_seconds": 0.5,
            "timeout_seconds": 60,
            "fields": [
                "status", "url", "health_url", "workspace", "desktop_home",
                "pid", "web_pid", "executor_pid", "app_pid", "owned",
                "reused_core", "first_run", "error", "started_at", "updated_at",
                "stopped_at",
            ],
            "no_secrets": True,
        },
        "env": {
            "PARTNER_DESKTOP_URL": "http://127.0.0.1:8765/",
            "PARTNER_DESKTOP_HEALTH_URL": "http://127.0.0.1:8765/healthz",
            "PARTNER_DESKTOP_READY_FILE": "<desktop home>/run/ready.json",
            "PARTNER_DESKTOP_WORKSPACE": "<workspace>",
            "PARTNER_DESKTOP_HOME": "<desktop home>",
            "PARTNER_DESKTOP_LOG_DIR": "<workspace>/logs",
            "PARTNER_DESKTOP_MODE": "local",
            "PARTNER_DESKTOP_PROTOCOL": str(PROTOCOL_VERSION),
            "PARTNER_DESKTOP_APP_PROTOCOL": "env|args",
        },
        "args": {
            "protocol_env": ["PartnerApp.exe"],
            "protocol_args": [
                "PartnerApp.exe", "--url", "<url>", "--ready-file", "<ready file>",
                "--workspace", "<workspace>", "--mode", "local",
            ],
            "note": (
                "env protocol keeps the unmodified PartnerApp working (it loads the "
                "fixed default 8765 URL); args protocol is the recommended partner-win "
                "change so the shell follows the ready file URL and survives port changes."
            ),
        },
        "launcher": {
            "start": ["python", "-m", "partner.desktop.launcher", "--app-exe", "PartnerApp.exe", "--exit-with-app"],
            "app_managed_start": ["python", "-m", "partner.desktop.launcher"],
            "plan": ["python", "-m", "partner.desktop.launcher", "--plan"],
            "status": ["python", "-m", "partner.desktop.launcher", "--status"],
            "stop": ["python", "-m", "partner.desktop.launcher", "--stop"],
            "stop_request_file": "<desktop home>/run/stop.request",
        },
        "flows": {
            "launcher_managed": [
                "shortcut -> pythonw -m partner.desktop.launcher --app-exe PartnerApp.exe --exit-with-app",
                "launcher: init first-run dirs (non-destructive) -> start web + executor -> wait /healthz -> write ready.json",
                "launcher: start PartnerApp.exe with env (and args in args protocol)",
                "PartnerApp loads url (env protocol: existing default 8765) / ready file url (args protocol)",
                "PartnerApp closes -> launcher stops the core processes it started",
            ],
            "app_managed": [
                "PartnerApp starts launcher child (pythonw -m partner.desktop.launcher)",
                "PartnerApp polls ready.json until status ready/failed (timeout ~60s)",
                "ready -> navigate WebView2 to ready.url; failed -> show ready.error + log path",
                "PartnerApp close -> write run/stop.request or run --stop; wait for ready.status=stopped",
            ],
        },
        "exit_codes": {
            "0": "stopped normally",
            "1": "generic error",
            "3": "port already in use / another workspace owns the port",
            "4": "local core failed to start or exited unexpectedly",
            "5": "PartnerApp failed to launch",
            "64": "usage error",
        },
        "first_run": {
            "check": "GET /api/desktop/first-run",
            "init": "POST /api/desktop/first-run/init (non-destructive: dirs + *.example + marker)",
            "model_config": "<workspace>/config/api.json",
            "permissions": "<workspace>/config/cua.json (disabled by default, manual approval)",
        },
    }


# ---------------------------------------------------------------------------
# Health / port probing
# ---------------------------------------------------------------------------


def probe_health(url: str, timeout: float = 2.0) -> tuple[int, dict[str, Any]]:
    """Default health opener: ``(status, payload)``; raises ConnectionError when down."""

    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(65536)
            status = int(getattr(response, "status", 200))
    except urllib.error.HTTPError as exc:
        return int(exc.code), {}
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise ConnectionError(str(exc)) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        payload = {}
    return status, payload if isinstance(payload, dict) else {}


def probe_port(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_health(
    url: str,
    *,
    timeout: float = DEFAULT_HEALTH_TIMEOUT,
    interval: float = DEFAULT_POLL_INTERVAL,
    opener: Optional[Callable[[str], tuple[int, dict[str, Any]]]] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Poll ``url`` until ``{"ok": true}`` or fail explicitly on timeout."""

    open_fn = opener or probe_health
    started = clock()
    last_error = "no response"
    while True:
        try:
            status, payload = open_fn(url)
            if int(status) == 200 and isinstance(payload, dict) and payload.get("ok") is True:
                return {
                    "ok": True,
                    "url": url,
                    "waited_seconds": max(0.0, clock() - started),
                    "payload": payload,
                }
            last_error = f"HTTP {status}"
        except Exception as exc:  # noqa: BLE001 - recorded as explicit failure
            last_error = f"{type(exc).__name__}: {exc}"
        remaining = float(timeout) - (clock() - started)
        if remaining <= 0:
            raise CoreStartError(
                f"local core health check failed after {float(timeout):.1f}s ({url}): {last_error}"
            )
        sleep(min(max(0.01, float(interval)), remaining))


# ---------------------------------------------------------------------------
# Ready file helpers
# ---------------------------------------------------------------------------


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(data)
    os.replace(tmp, path)


def read_ready(path: str | Path) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def ready_summary(path: str | Path) -> dict[str, Any]:
    """Secret-free subset of the ready file for status APIs."""

    ready = read_ready(path)
    if not ready:
        return {"present": False, "status": "absent", "ready_file": str(path)}
    keys = (
        "status", "mode", "url", "health_url", "workspace", "desktop_home",
        "port", "pid", "web_pid", "executor_pid", "app_pid", "owned",
        "reused_core", "first_run", "app_protocol", "started_at", "updated_at",
        "stopped_at", "error", "schema", "protocol_version",
    )
    out = {"present": True, "ready_file": str(path)}
    for key in keys:
        if key in ready:
            out[key] = ready[key]
    return out


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _signal_pid(pid: int, sig: int) -> bool:
    try:
        os.kill(int(pid), int(sig))
        return True
    except OSError:
        return False


def _proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace")


def _pid_looks_like(pid: int, markers: tuple[str, ...]) -> bool:
    """Best-effort guard before signalling a recorded PID (POSIX /proc)."""

    if not _pid_alive(pid):
        return False
    cmdline = _proc_cmdline(pid)
    if not cmdline:
        # No /proc (e.g. Windows): trust the ready file, which we only write
        # ourselves, and only for processes recorded as owned by this launcher.
        return True
    return any(marker and marker in cmdline for marker in markers)


class _ChildProcess:
    """Thin wrapper over ``subprocess.Popen`` with log-handle lifecycle."""

    def __init__(self, proc: subprocess.Popen, log_handle: Any = None) -> None:
        self._proc = proc
        self._log_handle = log_handle

    @property
    def pid(self) -> int:
        return int(self._proc.pid)

    def poll(self) -> Optional[int]:
        return self._proc.poll()

    def terminate(self) -> None:
        if self._proc.poll() is not None:
            return
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            self._proc.terminate()
        except OSError:
            pass

    def kill(self) -> None:
        if self._proc.poll() is not None:
            return
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            self._proc.kill()
        except OSError:
            pass

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        try:
            return self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        try:
            if self._log_handle is not None:
                self._log_handle.close()
        except OSError:
            pass


def _default_spawn(spec: SpawnSpec, env: Mapping[str, str], log_file: str) -> _ChildProcess:
    """Spawn one child, appending stdout/stderr to its log file."""

    stdout: Any = subprocess.DEVNULL
    stderr: Any = subprocess.DEVNULL
    handle = None
    if log_file:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(log_path, "ab")
        handle.write(f"\n=== {spec.name} launched {_now_iso()} ===\n".encode("utf-8"))
        handle.flush()
        stdout = handle
        stderr = subprocess.STDOUT
    kwargs: dict[str, Any] = {
        "cwd": spec.cwd or None,
        "env": dict(env),
        "stdin": subprocess.DEVNULL,
        "stdout": stdout,
        "stderr": stderr,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(list(spec.argv), **kwargs)
    return _ChildProcess(proc, handle)


class DesktopLauncher:
    """Starts, waits for, supervises and stops one local desktop core."""

    def __init__(
        self,
        plan: LaunchPlan,
        *,
        spawn: Optional[Callable[[SpawnSpec, Mapping[str, str], str], Any]] = None,
        opener: Optional[Callable[[str], tuple[int, dict[str, Any]]]] = None,
        port_probe: Optional[Callable[[str, int], bool]] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        executor_grace: float = DEFAULT_EXECUTOR_GRACE,
        stop_timeout: float = DEFAULT_STOP_TIMEOUT,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.plan = plan
        self.paths = DesktopPaths.from_env(home=plan.desktop_home, workspace=plan.workspace, environ=environ)
        self._spawn_fn = spawn or _default_spawn
        self._opener = opener or probe_health
        self._port_probe = port_probe or probe_port
        self._sleep = sleep
        self._clock = clock
        self._poll_interval = float(poll_interval)
        self._executor_grace = float(executor_grace)
        self._stop_timeout = float(stop_timeout)
        self._environ = os.environ if environ is None else environ
        self.children: dict[str, Any] = {}
        self._app_handle: Any = None
        self._owned = False
        self._reused_core = False
        self._first_run: dict[str, Any] = {}
        self._ready: dict[str, Any] = {}
        self._started_at = ""
        self._restarts = 0

    # -- env / logging -----------------------------------------------------
    def _base_env(self) -> dict[str, str]:
        env = dict(self._environ)
        for key in CLEARED_CHILD_ENV:
            env.pop(key, None)
        return env

    def _env_for(self, spec: SpawnSpec) -> dict[str, str]:
        env = self._base_env()
        if spec.name == "app":
            for key in CLEARED_CHILD_ENV:
                env.pop(key, None)
        env.update(spec.env_overrides)
        return env

    def _log(self, message: str) -> None:
        try:
            path = self.paths.launcher_log
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{_now_iso()} {message}\n")
        except OSError:
            pass

    # -- ready file --------------------------------------------------------
    def _base_ready(self, status: str) -> dict[str, Any]:
        plan = self.plan
        return {
            "schema": READY_SCHEMA,
            "protocol_version": PROTOCOL_VERSION,
            "status": status,
            "mode": plan.mode,
            "url": plan.url,
            "health_url": plan.health_url,
            "host": plan.host,
            "port": plan.port,
            "workspace": plan.workspace,
            "desktop_home": plan.desktop_home,
            "log_dir": plan.log_dir,
            "ready_file": plan.ready_file,
            "pid": os.getpid(),
            "web_pid": 0,
            "executor_pid": 0,
            "app_pid": 0,
            "owned": False,
            "reused_core": False,
            "first_run": self._first_run,
            "app_protocol": plan.app_protocol,
            "started_at": self._started_at,
            "updated_at": _now_iso(),
            "stopped_at": "",
            "error": "",
            "launcher": {"name": "partner.desktop.launcher", "version": LAUNCHER_VERSION},
        }

    def _write_ready(self, status: Optional[str] = None, **updates: Any) -> None:
        if not self._ready:
            self._ready = self._base_ready(status or "starting")
        if status:
            self._ready["status"] = status
        self._ready.update(updates)
        self._ready["updated_at"] = _now_iso()
        self._ready["web_pid"] = int(getattr(self.children.get("web"), "pid", 0) or 0)
        self._ready["executor_pid"] = int(getattr(self.children.get("executor"), "pid", 0) or 0)
        self._ready["app_pid"] = int(getattr(self._app_handle, "pid", 0) or 0)
        self._ready["owned"] = bool(self._owned)
        self._ready["reused_core"] = bool(self._reused_core)
        if self._first_run:
            self._ready["first_run"] = self._first_run
        try:
            _atomic_write_json(Path(self.plan.ready_file), self._ready)
        except OSError as exc:
            self._log(f"ready file write failed: {exc}")

    # -- probing / spawning ------------------------------------------------
    def _probe_existing(self) -> Optional[dict[str, Any]]:
        try:
            status, payload = self._opener(self.plan.health_url)
        except ConnectionError:
            try:
                busy = bool(self._port_probe(self.plan.host, self.plan.port))
            except Exception as exc:  # noqa: BLE001
                raise DesktopLaunchError(f"could not probe port {self.plan.port}: {exc}") from exc
            if busy:
                raise PortInUseError(
                    f"port {self.plan.port} is already in use by a non-Partner service; "
                    "close it or set PARTNER_DESKTOP_PORT"
                )
            return None
        except Exception as exc:  # noqa: BLE001
            raise DesktopLaunchError(
                f"could not probe existing core at {self.plan.health_url}: {type(exc).__name__}: {exc}"
            ) from exc
        if int(status) == 200 and isinstance(payload, dict) and payload.get("ok") is True:
            existing_ws = str(payload.get("workspace") or "")
            if existing_ws and existing_ws != str(self.plan.workspace):
                raise PortInUseError(
                    f"port {self.plan.port} already serves Partner workspace {existing_ws!r}, "
                    f"not {self.plan.workspace!r}; use another PARTNER_DESKTOP_PORT"
                )
            return payload
        raise PortInUseError(
            f"port {self.plan.port} is occupied by a service that is not a healthy "
            f"Partner core (HTTP {status} at {self.plan.health_url})"
        )

    def _spawn_child(self, spec: SpawnSpec) -> Any:
        env = self._env_for(spec)
        try:
            handle = self._spawn_fn(spec, env, spec.log_file)
        except OSError as exc:
            raise CoreStartError(
                f"failed to spawn {spec.name}: {type(exc).__name__}: {exc}"
            ) from exc
        self.children[spec.name] = handle
        self._log(f"spawned {spec.name} pid={getattr(handle, 'pid', 0)} log={spec.log_file}")
        return handle

    def _start_web(self) -> None:
        web_spec = next((spec for spec in self.plan.commands if spec.name == "web"), None)
        if web_spec is None:
            raise CoreStartError("launch plan has no web command")
        handle = self._spawn_child(web_spec)
        try:
            result = wait_for_health(
                self.plan.health_url,
                timeout=self.plan.health_timeout,
                interval=min(self._poll_interval, 1.0) if self._poll_interval else 0.5,
                opener=self._opener,
                clock=self._clock,
                sleep=self._sleep,
            )
        except CoreStartError as exc:
            self._terminate_handle(handle, "web")
            self.children.pop("web", None)
            raise CoreStartError(f"{exc}; see logs in {self.plan.log_dir}") from exc
        payload = result.get("payload") or {}
        existing_ws = str(payload.get("workspace") or "")
        if existing_ws and existing_ws != str(self.plan.workspace):
            self._terminate_handle(handle, "web")
            self.children.pop("web", None)
            raise PortInUseError(
                f"core on port {self.plan.port} reported workspace {existing_ws!r}, "
                f"expected {self.plan.workspace!r}"
            )
        if handle.poll() is not None:
            raise CoreStartError(
                f"web process exited immediately after health check (exit code {handle.poll()})"
            )

    def _start_executor(self) -> None:
        executor_spec = next((spec for spec in self.plan.commands if spec.name == "executor"), None)
        if executor_spec is None:
            raise CoreStartError("launch plan has no executor command")
        handle = self._spawn_child(executor_spec)
        steps = max(1, int(math.ceil(self._executor_grace / 0.1))) if self._executor_grace > 0 else 1
        for _ in range(steps):
            if handle.poll() is not None:
                raise CoreStartError(
                    f"executor exited during startup (exit code {handle.poll()}); see {self.plan.log_dir}"
                )
            if self._executor_grace > 0:
                self._sleep(0.1)
        if handle.poll() is not None:
            raise CoreStartError(
                f"executor exited during startup (exit code {handle.poll()}); see {self.plan.log_dir}"
            )

    def _start_app(self) -> None:
        spec = self.plan.app_command
        if spec is None:
            return
        env = self._env_for(spec)
        try:
            handle = self._spawn_fn(spec, env, "")
        except OSError as exc:
            raise AppLaunchError(
                f"failed to launch PartnerApp ({spec.argv[0]}): {type(exc).__name__}: {exc}"
            ) from exc
        self._app_handle = handle
        self._log(f"spawned app pid={getattr(handle, 'pid', 0)} protocol={self.plan.app_protocol}")

    # -- lifecycle ---------------------------------------------------------
    def _terminate_handle(self, handle: Any, label: str) -> None:
        if handle is None:
            return
        try:
            if handle.poll() is None:
                handle.terminate()
                deadline = self._clock() + self._stop_timeout
                while handle.poll() is None and self._clock() < deadline:
                    self._sleep(0.1)
                if handle.poll() is None:
                    handle.kill()
                    try:
                        handle.wait(timeout=2.0)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001 - cleanup must continue
            self._log(f"cleanup warning for {label}: {type(exc).__name__}: {exc}")
        finally:
            close = getattr(handle, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

    def _stop_owned(self, *, include_app: bool = True) -> None:
        for name in ("web", "executor"):
            handle = self.children.pop(name, None)
            if handle is not None:
                self._terminate_handle(handle, name)
                self._log(f"stopped {name}")
        if include_app and self._app_handle is not None:
            handle = self._app_handle
            self._app_handle = None
            self._terminate_handle(handle, "app")
            self._log("stopped app")

    def _prepare(self, stop_event: Any = None) -> None:
        self._started_at = _now_iso()
        self.paths.ensure_dirs()
        try:
            if self.paths.stop_request_file.exists():
                self.paths.stop_request_file.unlink()
        except OSError:
            pass
        self._ready = self._base_ready("starting")
        self._write_ready("starting")
        init = init_first_run(self.plan.workspace, home=self.plan.desktop_home)
        self._first_run = first_run_summary(init["first_run"])
        self._log(
            "first-run init: created=%d written=%d complete=%s blockers=%s"
            % (len(init["created"]), len(init["written"]),
               self._first_run.get("complete"), ",".join(self._first_run.get("blockers") or []))
        )
        self._write_ready("starting")

    def run(self, *, stop_event: Any = None, exit_with_app: bool = False) -> int:
        """Run the desktop core lifecycle; returns a documented exit code."""

        plan = self.plan
        try:
            self._prepare(stop_event)
            existing = self._probe_existing()
            if existing is not None:
                self._reused_core = True
                self._owned = False
                self._log(f"reusing existing healthy core at {plan.url} (workspace={plan.workspace})")
                self._write_ready("ready", error="")
            else:
                self._owned = True
                self._start_web()
                self._start_executor()
                self._write_ready("ready", error="")
            self._log(f"core ready at {plan.url}")
            if plan.app_command is not None:
                self._start_app()
                self._write_ready("ready", error="")
            if stop_event is not None and stop_event.is_set():
                return self._finish("stopped", EXIT_OK)
            return self._supervise(stop_event=stop_event, exit_with_app=exit_with_app)
        except PortInUseError as exc:
            self._fail(str(exc))
            self._stop_owned()
            return EXIT_PORT_IN_USE
        except CoreStartError as exc:
            self._fail(str(exc))
            self._stop_owned()
            return EXIT_CORE_FAILED
        except AppLaunchError as exc:
            self._fail(str(exc))
            self._stop_owned()
            return EXIT_APP_FAILED
        except DesktopLaunchError as exc:
            self._fail(str(exc))
            self._stop_owned()
            return EXIT_CORE_FAILED
        except KeyboardInterrupt:
            self._log("interrupted")
            return self._finish("stopped", EXIT_OK)
        except Exception as exc:  # noqa: BLE001 - last-resort explicit failure
            self._fail(f"{type(exc).__name__}: {exc}")
            self._stop_owned()
            return EXIT_ERROR

    def _supervise(self, *, stop_event: Any = None, exit_with_app: bool = False) -> int:
        plan = self.plan
        while True:
            if stop_event is not None and stop_event.is_set():
                self._log("stop requested (event)")
                return self._finish("stopped", EXIT_OK)
            try:
                if self.paths.stop_request_file.exists():
                    try:
                        self.paths.stop_request_file.unlink()
                    except OSError:
                        pass
                    self._log("stop requested (file)")
                    return self._finish("stopped", EXIT_OK)
            except OSError:
                pass
            app_exited = self._app_handle is not None and self._app_handle.poll() is not None
            if app_exited and exit_with_app:
                code = self._app_handle.poll() if self._app_handle is not None else 0
                self._log(f"PartnerApp exited (code {code}); stopping core")
                self._app_handle = None
                return self._finish("stopped", EXIT_OK)
            if app_exited and not exit_with_app and self._app_handle is not None:
                # Leave the core running; keep supervising until signalled.
                self._app_handle = None
                self._write_ready("ready")
            if self._owned:
                for name in ("web", "executor"):
                    handle = self.children.get(name)
                    if handle is not None and handle.poll() is not None:
                        code = handle.poll()
                        error = f"{name} exited unexpectedly (exit code {code}); see {plan.log_dir}"
                        self._log(error)
                        return self._finish("failed", EXIT_CORE_FAILED, error=error)
            self._sleep(self._poll_interval)

    def _fail(self, error: str) -> None:
        safe = str(error or "launch failed")[:1000]
        self._log(f"launch failed: {safe}")
        try:
            self._write_ready("failed", error=safe, stopped_at=_now_iso())
        except Exception:  # noqa: BLE001
            pass

    def _finish(self, status: str, code: int, *, error: str = "") -> int:
        self._stop_owned()
        updates: dict[str, Any] = {"error": str(error or "")[:1000]}
        if status == "stopped":
            updates["stopped_at"] = _now_iso()
        try:
            self._write_ready(status, **updates)
        except Exception:  # noqa: BLE001
            pass
        return code


# ---------------------------------------------------------------------------
# Stop / status helpers
# ---------------------------------------------------------------------------


def stop_running(
    *,
    home: Optional[str | Path] = None,
    workspace: Optional[str | Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    timeout: float = DEFAULT_STOP_TIMEOUT,
    force: bool = False,
    alive: Optional[Callable[[int], bool]] = None,
    signal_fn: Optional[Callable[[int, int], bool]] = None,
    looks_like: Optional[Callable[[int, tuple[str, ...]], bool]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Gracefully stop a desktop core recorded in ``run/ready.json``.

    Writes ``run/stop.request`` first (works on Windows where ``os.kill`` is
    abrupt), waits for the launcher to stop its own children, and only falls
    back to signalling recorded owned PIDs when the launcher is gone.
    """

    env = os.environ if environ is None else environ
    paths = DesktopPaths.from_env(home=str(home) if home else None,
                                  workspace=str(workspace) if workspace else None,
                                  environ=env)
    ready = read_ready(paths.ready_file)
    alive_fn = alive or _pid_alive
    signal_impl = signal_fn or _signal_pid
    looks_fn = looks_like or _pid_looks_like
    result: dict[str, Any] = {
        "ok": True,
        "stopped": False,
        "already_stopped": False,
        "launcher_pid": 0,
        "signalled": [],
        "ready_file": str(paths.ready_file),
        "state": str(ready.get("status") or "absent"),
        "message": "",
    }
    if not ready:
        result.update({"stopped": False, "already_stopped": True,
                       "message": "no desktop ready file; nothing to stop"})
        return result
    launcher_pid = int(ready.get("pid") or 0)
    result["launcher_pid"] = launcher_pid

    def _owned_children() -> list[tuple[str, int, tuple[str, ...]]]:
        found: list[tuple[str, int, tuple[str, ...]]] = []
        if not ready.get("owned"):
            return found
        for key, marker in (
            ("web_pid", ("run_partner_web.py",)),
            ("executor_pid", ("run_executor.py",)),
            ("app_pid", ("PartnerApp",)),
        ):
            pid = int(ready.get(key) or 0)
            if not pid:
                continue
            if looks_fn(pid, marker):
                found.append((key, pid, marker))
            else:
                result.setdefault("skipped", []).append(
                    {"pid": pid, "target": key, "reason": "pid not recognised"}
                )
        return found

    def _terminate_children(children: list[tuple[str, int, tuple[str, ...]]]) -> list[int]:
        for key, pid, _marker in children:
            if alive_fn(pid):
                signal_impl(pid, signal.SIGTERM)
                result["signalled"].append({"pid": pid, "target": key})
        deadline = clock() + max(0.5, min(3.0, float(timeout)))
        while any(alive_fn(pid) for _key, pid, _m in children) and clock() < deadline:
            sleep(0.1)
        still = [pid for _key, pid, _m in children if alive_fn(pid)]
        if still and force:
            for _key, pid, _m in children:
                if alive_fn(pid):
                    signal_impl(pid, signal.SIGKILL)
                    result["signalled"].append({"pid": pid, "target": "kill"})
            deadline = clock() + 1.0
            while any(alive_fn(pid) for _key, pid, _m in children) and clock() < deadline:
                sleep(0.1)
            still = [pid for _key, pid, _m in children if alive_fn(pid)]
        return still

    launcher_alive = bool(launcher_pid and alive_fn(launcher_pid))
    if not launcher_alive:
        children = _owned_children()
        if not children:
            result.update({
                "stopped": True,
                "already_stopped": True,
                "state": str(ready.get("status") or "stopped"),
                "message": "desktop launcher is not running; no owned child processes remain",
            })
            _cleanup_request_file(paths)
            return result
        still = _terminate_children(children)
        _cleanup_request_file(paths)
        if still:
            result.update({"ok": False, "message": f"could not stop owned pids {still}"})
            return result
        result.update({"stopped": True, "state": "stopped",
                       "message": "desktop launcher was gone; stopped recorded owned children"})
        return result

    # 1) Request a graceful stop through the filesystem (cross-platform).
    try:
        paths.stop_request_file.parent.mkdir(parents=True, exist_ok=True)
        paths.stop_request_file.write_text(_now_iso() + "\n", encoding="utf-8")
    except OSError:
        pass
    deadline = clock() + max(0.1, float(timeout))
    while launcher_alive and clock() < deadline:
        sleep(0.1)
        launcher_alive = bool(alive_fn(launcher_pid))
    if not launcher_alive:
        children = _owned_children()
        still = _terminate_children(children) if children else []
        _cleanup_request_file(paths)
        latest = read_ready(paths.ready_file)
        if still:
            result.update({"ok": False, "message": f"could not stop owned pids {still}"})
            return result
        result.update({
            "stopped": True,
            "state": str(latest.get("status") or "stopped"),
            "message": "desktop core stopped via stop.request",
        })
        return result

    # 2) Launcher did not react: signal it, then recorded owned children.
    result["signalled"].append({"pid": launcher_pid, "target": "launcher"})
    signal_impl(launcher_pid, signal.SIGTERM)
    deadline = clock() + max(0.1, float(timeout))
    while alive_fn(launcher_pid) and clock() < deadline:
        sleep(0.1)
    children = _owned_children()
    still = _terminate_children(children) if children else []
    _cleanup_request_file(paths)
    if still:
        result.update({"ok": False, "message": f"could not stop owned pids {still}"})
        return result
    result.update({
        "stopped": True,
        "state": "stopped" if not alive_fn(launcher_pid) else "stopping",
        "message": "desktop core stopped (fallback signal)",
    })
    return result


def _cleanup_request_file(paths: DesktopPaths) -> None:
    try:
        paths.stop_request_file.unlink()
    except OSError:
        pass


def launcher_status(
    *,
    home: Optional[str | Path] = None,
    workspace: Optional[str | Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    opener: Optional[Callable[[str], tuple[int, dict[str, Any]]]] = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    paths = DesktopPaths.from_env(home=str(home) if home else None,
                                  workspace=str(workspace) if workspace else None,
                                  environ=env)
    ready = ready_summary(paths.ready_file)
    health: dict[str, Any] = {"reachable": False}
    url = str(ready.get("health_url") or "")
    if not url:
        env_port = str(env.get("PARTNER_DESKTOP_PORT") or env.get("PARTNER_PORT") or DEFAULT_PORT)
        try:
            port = int(env_port)
        except ValueError:
            port = DEFAULT_PORT
        url = f"http://127.0.0.1:{port}/healthz"
    if url:
        open_fn = opener or probe_health
        try:
            status, payload = open_fn(url)
            health = {"reachable": int(status) == 200 and bool(payload.get("ok")),
                      "http_status": int(status), "workspace": str(payload.get("workspace") or "")}
        except Exception as exc:  # noqa: BLE001
            health = {"reachable": False, "error": f"{type(exc).__name__}: {exc}"}
    launcher_pid = int(ready.get("pid") or 0)
    return {
        "ok": True,
        "schema": "partner.desktop.launcher_status/v1",
        "ready": ready,
        "launcher_alive": bool(launcher_pid and _pid_alive(launcher_pid)),
        "health": health,
        "desktop_home": str(paths.home),
        "workspace": str(paths.workspace),
        "log_dir": str(paths.log_dir),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Partner desktop local-core launcher (no second runtime; starts web + executor)"
    )
    parser.add_argument("--workspace", default="", help="local workspace (default: <desktop home>/workspace)")
    parser.add_argument("--home", default="", help="desktop home (default: PARTNER_DESKTOP_HOME or per-user data dir)")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--mode", default="local", choices=["local", "remote"])
    parser.add_argument("--app-exe", default="", help="existing PartnerApp.exe to launch after the core is ready")
    parser.add_argument("--app-protocol", default="env", choices=["env", "args"])
    parser.add_argument("--exit-with-app", action="store_true", help="stop owned core processes when PartnerApp exits")
    parser.add_argument("--health-timeout", type=float, default=DEFAULT_HEALTH_TIMEOUT)
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument("--plan", action="store_true", help="print the launch plan JSON and exit")
    parser.add_argument("--status", action="store_true", help="print launcher status JSON and exit")
    parser.add_argument("--stop", action="store_true", help="gracefully stop a recorded desktop core")
    parser.add_argument("--stop-timeout", type=float, default=DEFAULT_STOP_TIMEOUT)
    parser.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    def _paths() -> DesktopPaths:
        return DesktopPaths.from_env(home=args.home or None, workspace=args.workspace or None)

    try:
        if args.stop:
            result = stop_running(
                home=args.home or None, workspace=args.workspace or None,
                timeout=args.stop_timeout, force=bool(args.force),
            )
            _print_json(result)
            return EXIT_OK if result.get("ok") else EXIT_ERROR
        if args.status:
            _print_json(launcher_status(home=args.home or None, workspace=args.workspace or None))
            return EXIT_OK
        plan = plan_launch(
            home=args.home or None,
            workspace=args.workspace or None,
            port=args.port,
            host=args.host,
            mode=args.mode,
            app_exe=args.app_exe or None,
            app_protocol=args.app_protocol,
            health_timeout=args.health_timeout,
        )
        if args.plan:
            _print_json(plan.to_dict())
            return EXIT_OK
    except DesktopLaunchError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return EXIT_USAGE
    except DesktopPathError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return EXIT_USAGE

    stop_event = None
    try:
        import threading

        stop_event = threading.Event()

        def _handle(_signum: int, _frame: Any) -> None:
            stop_event.set()

        for signame in ("SIGTERM", "SIGINT"):
            handler = getattr(signal, signame, None)
            if handler is not None:
                try:
                    signal.signal(handler, _handle)
                except (ValueError, OSError):
                    pass
    except Exception:  # noqa: BLE001 - signals are best-effort
        stop_event = None

    launcher = DesktopLauncher(
        plan,
        poll_interval=args.poll_interval,
        stop_timeout=args.stop_timeout,
    )
    try:
        code = launcher.run(stop_event=stop_event, exit_with_app=bool(args.exit_with_app))
    except Exception as exc:  # noqa: BLE001 - last-resort explicit failure
        launcher._fail(f"{type(exc).__name__}: {exc}")
        launcher._stop_owned()
        code = EXIT_ERROR
    if code != EXIT_OK:
        _print_json({"ok": False, "exit_code": code, "ready_file": plan.ready_file,
                     "log_dir": plan.log_dir, "error": launcher._ready.get("error", "")})
    return int(code)


__all__ = [
    "AppLaunchError",
    "CoreStartError",
    "DEFAULT_PORT",
    "DesktopLaunchError",
    "DesktopLauncher",
    "EXIT_APP_FAILED",
    "EXIT_CORE_FAILED",
    "EXIT_OK",
    "EXIT_PORT_IN_USE",
    "EXIT_USAGE",
    "LAUNCHER_SCHEMA",
    "LaunchPlan",
    "PortInUseError",
    "READY_SCHEMA",
    "SpawnSpec",
    "UnsupportedModeError",
    "desktop_launch_contract",
    "find_repo_root",
    "launcher_status",
    "main",
    "plan_launch",
    "probe_health",
    "probe_port",
    "read_ready",
    "ready_summary",
    "stop_running",
    "wait_for_health",
]

if __name__ == "__main__":
    raise SystemExit(main())
