"""Windows desktop compatibility: shims, workspace resolution, runtime root.

The desktop core (``partner`` CLI launcher -> web + executor) has to boot on a
plain Windows Python where POSIX-only primitives are missing and no
``~/.partner_workspace`` pointer file exists (the launcher passes
``PARTNER_WORKSPACE`` instead).  These tests pin the behaviour of the
compatibility layer and the env-first workspace resolution.
"""
from __future__ import annotations

import os

from partner import _compat
from partner.utils import workspace


def test_pid_alive_positive_for_current_process() -> None:
    assert _compat.pid_alive(os.getpid()) is True


def test_pid_alive_rejects_invalid_pids() -> None:
    assert _compat.pid_alive(0) is False
    assert _compat.pid_alive(-1) is False
    assert _compat.pid_alive("not-a-pid") is False
    assert _compat.pid_alive(2**31 - 1) is False


def test_compat_platform_flag_and_shims() -> None:
    assert _compat.IS_WINDOWS == (os.name == "nt")
    if _compat.IS_WINDOWS:
        # On Windows the shims must be installed at import time.
        import fcntl  # noqa: F401  (shim from partner._compat)

        assert hasattr(fcntl, "flock")
        assert hasattr(os, "fchmod")
        assert hasattr(os, "killpg")
    else:
        # POSIX is the reference platform: nothing is monkeypatched.
        assert callable(_compat.kill_process_tree)
        assert callable(_compat.pid_alive)


def test_workspace_env_wins_over_pointer(monkeypatch, tmp_path) -> None:
    pointer_ws = tmp_path / "pointer-ws"
    pointer_ws.mkdir()
    (tmp_path / ".partner_workspace").write_text(str(pointer_ws), encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path / "env-ws"))
    assert workspace.workspace_from_env_or_pointer() == os.path.abspath(
        str(tmp_path / "env-ws")
    )


def test_workspace_pointer_fallback(monkeypatch, tmp_path) -> None:
    pointer_ws = tmp_path / "pointer-ws"
    pointer_ws.mkdir()
    (tmp_path / ".partner_workspace").write_text(str(pointer_ws) + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("PARTNER_WORKSPACE", raising=False)
    assert workspace.workspace_from_env_or_pointer() == str(pointer_ws)


def test_workspace_without_env_or_pointer_is_empty(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("PARTNER_WORKSPACE", raising=False)
    assert workspace.workspace_from_env_or_pointer() == ""


def test_runtime_root_windows_default_inside_project(monkeypatch, tmp_path) -> None:
    from partner.index import runtime_storage

    monkeypatch.setattr(runtime_storage, "_is_windows", lambda: True)
    monkeypatch.delenv("PARTNER_RUNTIME_ROOT", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    root = runtime_storage.resolve_runtime_root(project)
    assert root == project / "state" / "runtime"
    assert root.is_dir()


def test_runtime_root_linux_default_is_outside_project(monkeypatch, tmp_path) -> None:
    from partner.index import runtime_storage

    monkeypatch.setattr(runtime_storage, "_is_windows", lambda: False)
    monkeypatch.delenv("PARTNER_RUNTIME_ROOT", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    # The Linux default goes to the native default root (which may be on a
    # read-only path in tests); just assert the windows branch is not taken.
    default_root = str(runtime_storage.NATIVE_DEFAULT_ROOT)
    monkeypatch.setattr(runtime_storage, "NATIVE_DEFAULT_ROOT", tmp_path / "native-root")
    root = runtime_storage.resolve_runtime_root(project)
    assert root == tmp_path / "native-root"
    assert default_root  # keep the original value referenced
