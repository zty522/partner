"""Filesystem layout + confinement helpers for the desktop core.

The desktop product keeps a *desktop home* (user data root) separate from the
*install* directory, and puts the local Partner workspace inside that home by
default::

    <desktop home>/                     Windows: %LOCALAPPDATA%\\Partner
      workspace/                        PARTNER_WORKSPACE (or <home>/workspace)
        config/  state/  logs/  projects/
      config/                           desktop-only config (remote.json, ...)
      remote/                           remote-extension config + caches (separate!)
      run/                              ready.json + launcher state
      logs/                             launcher logs (workspace/logs is the core log dir)

Remote data never lands in the local workspace: remote profiles live in
``<home>/config`` and cached remote job snapshots live under ``<home>/remote``.
Every path that is derived from user input goes through :func:`safe_join` or
:func:`resolve_profile_dir` so ``..`` / absolute paths cannot escape their root.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

APP_NAME = "Partner"
DESKTOP_HOME_ENV = "PARTNER_DESKTOP_HOME"
WORKSPACE_ENV = "PARTNER_WORKSPACE"
DEFAULT_WORKSPACE_DIRNAME = "workspace"
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_PROFILE_NAME = 32


class DesktopPathError(ValueError):
    """Raised when a desktop path would escape its confined root."""


def default_desktop_home(environ: Optional[Mapping[str, str]] = None) -> Path:
    """Return the per-user desktop data root (overridable by env)."""

    env = os.environ if environ is None else environ
    override = str(env.get(DESKTOP_HOME_ENV) or "").strip()
    if override:
        return _resolve_absolute(override, "PARTNER_DESKTOP_HOME")
    if os.name == "nt":
        base = str(env.get("LOCALAPPDATA") or "").strip()
        if not base:
            base = str(Path.home() / "AppData" / "Local")
        return (Path(base).expanduser() / APP_NAME).resolve()
    xdg = str(env.get("XDG_DATA_HOME") or "").strip()
    base_path = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return (base_path / "partner-desktop").resolve()


def _resolve_absolute(raw: str, label: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise DesktopPathError(f"{label} must be an absolute path: {raw!r}")
    resolved = path.resolve()
    if resolved == resolved.parent:
        raise DesktopPathError(f"{label} must not be a filesystem root: {raw!r}")
    return resolved


def resolve_desktop_home(override: Optional[str] = None,
                         environ: Optional[Mapping[str, str]] = None) -> Path:
    if override:
        return _resolve_absolute(str(override), "desktop home")
    return default_desktop_home(environ)


def resolve_workspace(home: Path, override: Optional[str] = None,
                      environ: Optional[Mapping[str, str]] = None) -> Path:
    """Resolve the local workspace.

    Default is ``<home>/workspace``.  An explicit ``--workspace`` or
    ``PARTNER_WORKSPACE`` may point elsewhere, but it must be absolute and
    must not be a filesystem root or the user's home directory itself (the
    workspace root receives state/logs/config, so pointing it at ``$HOME``
    would scatter app files across the profile).
    """

    env = os.environ if environ is None else environ
    raw = str(override or env.get(WORKSPACE_ENV) or "").strip()
    if not raw:
        return (home / DEFAULT_WORKSPACE_DIRNAME).resolve()
    path = _resolve_absolute(raw, "workspace")
    if path == Path.home().resolve():
        raise DesktopPathError("workspace must not be the user home directory itself")
    if path == home:
        raise DesktopPathError("workspace must not be the desktop data root itself")
    return path


def is_within(path: str | Path, root: str | Path) -> bool:
    """True when ``path`` resolves to ``root`` or a descendant of it."""

    try:
        candidate = Path(path).expanduser().resolve()
        base = Path(root).expanduser().resolve()
        candidate.relative_to(base)
        return True
    except (OSError, ValueError):
        return False


def safe_join(root: str | Path, *parts: str) -> Path:
    """Join untrusted relative parts under ``root``, rejecting escapes."""

    base = Path(root).expanduser().resolve()
    candidate = base
    for part in parts:
        text = str(part or "")
        if not text:
            continue
        if "\x00" in text:
            raise DesktopPathError("path part contains NUL")
        piece = Path(text)
        if piece.is_absolute() or piece.anchor:
            raise DesktopPathError(f"absolute path part not allowed: {text!r}")
        if any(segment == ".." for segment in piece.parts):
            raise DesktopPathError(f"parent traversal not allowed: {text!r}")
        candidate = candidate.joinpath(*piece.parts)
    resolved = candidate.resolve()
    if not is_within(resolved, base):
        raise DesktopPathError(f"path escapes confined root: {resolved}")
    return resolved


def sanitize_profile_name(value: str, *, fallback: str = "default") -> str:
    """Return a safe remote profile identifier (also used as a directory name)."""

    raw = str(value or "").strip().lower()
    if not raw:
        return fallback
    if not PROFILE_RE.match(raw):
        raise DesktopPathError(
            f"invalid remote profile name {value!r}; use 1-32 chars [a-z0-9_-]"
        )
    return raw


def resolve_profile_dir(remote_root: str | Path, profile: str) -> Path:
    name = sanitize_profile_name(profile)
    return safe_join(remote_root, name)


@dataclass(frozen=True)
class DesktopPaths:
    """Resolved paths for one desktop home + local workspace."""

    home: Path
    workspace: Path

    @classmethod
    def from_env(cls, *, home: Optional[str | Path] = None,
                 workspace: Optional[str | Path] = None,
                 environ: Optional[Mapping[str, str]] = None) -> "DesktopPaths":
        env = os.environ if environ is None else environ
        resolved_home = resolve_desktop_home(str(home) if home else None, env)
        resolved_workspace = resolve_workspace(
            resolved_home, str(workspace) if workspace else None, env
        )
        return cls(home=resolved_home, workspace=resolved_workspace)

    # -- core workspace paths (existing Partner layout) --------------------
    @property
    def config_dir(self) -> Path:
        return self.workspace / "config"

    @property
    def state_dir(self) -> Path:
        return self.workspace / "state"

    @property
    def desktop_state_dir(self) -> Path:
        return self.state_dir / "desktop"

    @property
    def first_run_marker(self) -> Path:
        return self.desktop_state_dir / "first_run.json"

    @property
    def log_dir(self) -> Path:
        return self.workspace / "logs"

    @property
    def projects_dir(self) -> Path:
        return self.workspace / "projects"

    # -- desktop-home paths ------------------------------------------------
    @property
    def desktop_config_dir(self) -> Path:
        return self.home / "config"

    @property
    def desktop_config(self) -> Path:
        return self.desktop_config_dir / "desktop.json"

    @property
    def remote_config(self) -> Path:
        return self.desktop_config_dir / "remote.json"

    @property
    def remote_token_file(self) -> Path:
        return self.desktop_config_dir / "remote.token"

    @property
    def remote_dir(self) -> Path:
        return self.home / "remote"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def ready_file(self) -> Path:
        return self.run_dir / "ready.json"

    @property
    def stop_request_file(self) -> Path:
        return self.run_dir / "stop.request"

    @property
    def launcher_log(self) -> Path:
        return self.log_dir / "launcher.log"

    @property
    def web_log(self) -> Path:
        return self.log_dir / "web_console.log"

    @property
    def executor_log(self) -> Path:
        return self.log_dir / "executor.log"

    def remote_cache_dir(self, profile: str = "default") -> Path:
        return resolve_profile_dir(self.remote_dir, profile)

    def ensure_dirs(self) -> list[str]:
        """Create the workspace/log/config/state/run dirs; never overwrites."""

        created: list[str] = []
        targets = (
            self.home,
            self.workspace,
            self.config_dir,
            self.state_dir,
            self.desktop_state_dir,
            self.log_dir,
            self.projects_dir,
            self.desktop_config_dir,
            self.remote_dir,
            self.run_dir,
        )
        for target in targets:
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
                created.append(str(target))
        return created

    def to_summary(self) -> dict[str, str]:
        return {
            "desktop_home": str(self.home),
            "workspace": str(self.workspace),
            "config_dir": str(self.config_dir),
            "state_dir": str(self.state_dir),
            "log_dir": str(self.log_dir),
            "desktop_config_dir": str(self.desktop_config_dir),
            "remote_dir": str(self.remote_dir),
            "run_dir": str(self.run_dir),
            "ready_file": str(self.ready_file),
        }


__all__ = [
    "APP_NAME",
    "DEFAULT_WORKSPACE_DIRNAME",
    "DESKTOP_HOME_ENV",
    "DesktopPathError",
    "DesktopPaths",
    "PROFILE_RE",
    "WORKSPACE_ENV",
    "default_desktop_home",
    "is_within",
    "resolve_desktop_home",
    "resolve_profile_dir",
    "resolve_workspace",
    "safe_join",
    "sanitize_profile_name",
]
