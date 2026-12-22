# -*- coding: utf-8 -*-
"""Windows compatibility shims (no-op on POSIX; activated when os.name == "nt").

POSIX is the reference platform.  The local desktop core (web + executor) also
has to boot on Windows, where a handful of POSIX-only primitives are missing:

* ``fcntl.flock``       -> ``msvcrt.locking`` on one byte at offset 0 with the
                           same blocking / ``LOCK_NB`` semantics;
* ``signal.SIGKILL``    -> ``SIGTERM`` (Windows kills unconditionally);
* ``os.getpgid/killpg`` -> process tree via ``taskkill /T``;
* ``os.fchmod``         -> no-op (Windows permissions are ACL based);
* ``os.kill(pid, 0)``   -> :func:`pid_alive` (``os.kill(pid, 0)`` terminates
                           the process on Windows!);
* ``Popen(start_new_session=True)`` -> ``CREATE_NEW_PROCESS_GROUP``.

Importing :mod:`partner` applies the shims automatically.
"""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time

IS_WINDOWS = os.name == "nt"

# fcntl operation values (same numbers as Linux LOCK_*; only used by the shim).
_LOCK_SH = 1
_LOCK_EX = 2
_LOCK_NB = 4
_LOCK_UN = 8


def pid_alive(pid: int) -> bool:
    """Return True when *pid* refers to a live process (cross-platform)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError, ValueError):
        return False


def kill_process_tree(pid: int) -> None:
    """Best-effort hard kill of *pid* and its children (timeout handling)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _install_fcntl_shim() -> None:
    if "fcntl" in sys.modules:
        return
    try:
        import fcntl  # noqa: F401  (POSIX: real module)
        return
    except ImportError:
        pass
    import msvcrt
    import types

    def _as_fd(file):
        return file.fileno() if hasattr(file, "fileno") else int(file)

    def flock(file, operation: int) -> None:
        """Emulate ``fcntl.flock`` with ``msvcrt.locking`` on byte 0."""
        fd = _as_fd(file)
        if operation & _LOCK_UN:
            pos = os.lseek(fd, 0, os.SEEK_CUR)
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                try:
                    os.lseek(fd, pos, os.SEEK_SET)
                except OSError:
                    pass
            return
        nonblocking = bool(operation & _LOCK_NB)
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    return
                except OSError as exc:
                    if nonblocking:
                        raise BlockingIOError(errno.EAGAIN, "file is locked") from exc
                    time.sleep(0.02)
        finally:
            try:
                os.lseek(fd, pos, os.SEEK_SET)
            except OSError:
                pass

    mod = types.ModuleType("fcntl")
    mod.flock = flock  # type: ignore[attr-defined]
    mod.LOCK_SH = _LOCK_SH  # type: ignore[attr-defined]
    mod.LOCK_EX = _LOCK_EX  # type: ignore[attr-defined]
    mod.LOCK_NB = _LOCK_NB  # type: ignore[attr-defined]
    mod.LOCK_UN = _LOCK_UN  # type: ignore[attr-defined]
    mod.__doc__ = "Windows fcntl compatibility shim (partner._compat)"
    sys.modules["fcntl"] = mod


def find_posix_shell() -> "str | None":
    """Locate a POSIX shell for child commands on Windows.

    The runtime executes project actions through ``bash -c``.  Windows has no
    ``/bin/bash``: prefer a real Git Bash / Git ``sh`` installation and skip
    the Windows Store ``WindowsApps\\bash.exe`` stub (it only launches WSL).
    ``PARTNER_BASH`` overrides the search; ``None`` means no POSIX shell is
    available and callers should fall back to PowerShell.
    """
    if not IS_WINDOWS:
        return None
    import shutil

    override = os.environ.get("PARTNER_BASH", "").strip()
    candidates: list[str] = [override] if override else []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "USERPROFILE"):
        base = os.environ.get(env_name, "")
        if not base:
            continue
        candidates += [
            os.path.join(base, "Git", "bin", "bash.exe"),
            os.path.join(base, "Git", "usr", "bin", "bash.exe"),
            os.path.join(base, "Git", "usr", "bin", "sh.exe"),
            os.path.join(base, "Programs", "Git", "bin", "bash.exe"),
            os.path.join(base, "partner-win", "tools", "minigit", "usr", "bin", "sh.exe"),
            os.path.join(base, "partner-win", "tools", "minigit", "usr", "bin", "bash.exe"),
        ]
    # Relocatable MinGit / Git shipped next to the installed product or venv.
    try:
        from pathlib import Path

        here = Path(sys.executable).resolve()
        for parent in list(here.parents)[:4]:
            candidates += [
                str(parent / "tools" / "minigit" / "usr" / "bin" / "sh.exe"),
                str(parent / "MinGit" / "usr" / "bin" / "sh.exe"),
                str(parent / "Git" / "bin" / "bash.exe"),
            ]
    except Exception:
        pass
    for name in ("bash", "sh"):
        found = shutil.which(name)
        if found and "WindowsApps" not in found:
            candidates.append(found)
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if os.path.isfile(candidate):
            return candidate
    return None


def posix_shell_argv(command: str, shell: "str | None" = None) -> list[str]:
    """Build the argv for one shell command executed through a POSIX shell.

    Returns an empty list when no POSIX shell is available.
    """
    exe = shell or find_posix_shell()
    if not exe:
        return []
    name = os.path.basename(exe).lower()
    if name.startswith("sh"):
        # Git's ``sh`` is bash in POSIX mode and supports pipefail; tolerate
        # minimal shells that do not.
        script = "set -o pipefail 2>/dev/null || true\n" + command
    else:
        script = "set -o pipefail\n" + command
    return [exe, "-c", script]


def ensure_python_alias() -> None:
    """On Windows, expose the running interpreter as ``python3.exe``.

    Model-authored commands routinely call ``python3``.  A venv only ships
    ``python.exe``; copying the (small) redirector stub next to it keeps the
    venv resolution working because the alias sits in the same directory.
    """
    if not IS_WINDOWS:
        return
    from pathlib import Path

    exe = Path(sys.executable)
    if exe.name.lower() not in ("python.exe", "pythonw.exe"):
        return
    alias = exe.with_name("python3.exe")
    try:
        if not alias.exists():
            import shutil

            shutil.copyfile(exe, alias)
    except OSError:
        pass


def _install_popen_shim() -> None:
    original = subprocess.Popen.__init__
    if getattr(original, "_partner_compat", False):
        return

    def __init__(self, *args, **kwargs):  # noqa: N807
        if kwargs.pop("start_new_session", False):
            kwargs["creationflags"] = int(kwargs.get("creationflags", 0)) | int(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        return original(self, *args, **kwargs)

    __init__._partner_compat = True  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]


def install() -> None:
    """Install the Windows shims (idempotent; called from partner/__init__)."""
    if not IS_WINDOWS:
        return
    _install_fcntl_shim()
    _install_popen_shim()
    if not hasattr(signal, "SIGKILL"):
        signal.SIGKILL = signal.SIGTERM  # type: ignore[attr-defined]
    if not hasattr(os, "getpgid"):
        os.getpgid = lambda pid: pid  # type: ignore[attr-defined]
    if not hasattr(os, "killpg"):
        def _killpg(pgid, sig):  # noqa: ANN001
            kill_process_tree(pgid)
        os.killpg = _killpg  # type: ignore[attr-defined]
    if not hasattr(os, "fchmod"):
        os.fchmod = lambda fd, mode: None  # type: ignore[attr-defined]


install()
