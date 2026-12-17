"""`partner` console script (GitHub command-line install): banner, ready line, passthroughs.

The launch contract itself is covered by ``tests/test_desktop_launcher.py``;
these tests only pin the thin human-facing layer in ``partner.desktop.cli``:
the startup banner, the "ready" notice read from ``run/ready.json``, the API
settings first-run hint, and byte-for-byte passthrough for ``--plan`` /
``--status`` / ``--stop`` / ``--help``. No processes, no network.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from partner.desktop import cli

READY = "http://127.0.0.1:18999/"


def _write_ready(home: Path, **fields: Any) -> Path:
    path = home / "run" / "ready.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "schema": "partner.desktop.ready/v1",
        "protocol_version": 1,
        "mode": "local",
        "workspace": str(home / "workspace"),
        "desktop_home": str(home),
        "pid": os.getpid(),
    }
    payload.update(fields)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PARTNER_DESKTOP_PORT", "PARTNER_PORT", "PARTNER_WEB_PORT", "PARTNER_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "READY_POLL_SECONDS", 0.02)
    monkeypatch.setattr(cli, "READY_WATCH_TIMEOUT", 5.0)


def _install_fake_launcher(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    *,
    writes_ready: bool = True,
    code: int = 0,
    hold: float = 0.3,
) -> list[list[str]]:
    """Replace the blocking launcher: record argv, optionally publish ready.json."""

    calls: list[list[str]] = []

    def fake(argv: list[str]) -> int:
        calls.append(list(argv))
        if writes_ready:
            url = READY
            _write_ready(
                home,
                status="starting",
                url=url,
                started_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:01Z",
            )
            time.sleep(0.08)
            _write_ready(
                home,
                status="ready",
                url=url,
                started_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:02Z",
            )
        time.sleep(hold)
        return code

    monkeypatch.setattr(cli, "launcher_main", fake)
    return calls


def _start_args(home: Path, workspace: Path, port: int = 18999) -> list[str]:
    return ["--home", str(home), "--workspace", str(workspace), "--port", str(port)]


def test_start_prints_banner_ready_line_and_api_hint(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    calls = _install_fake_launcher(monkeypatch, home)

    code = cli.main(_start_args(home, workspace))

    out = capsys.readouterr().out
    assert code == 0
    assert calls == [_start_args(home, workspace)]
    assert "Partner 正在启动" in out
    assert str(workspace) in out
    assert READY in out
    assert "已就绪" in out
    assert out.count("已就绪") == 1
    assert "API 设置" in out


def test_start_hides_api_hint_once_config_exists(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    config = workspace / "config"
    config.mkdir(parents=True)
    (config / "api.json").write_text("{}", encoding="utf-8")
    _install_fake_launcher(monkeypatch, home)

    assert cli.main(_start_args(home, workspace)) == 0

    out = capsys.readouterr().out
    assert "API 设置" not in out
    assert "已就绪" in out


def test_default_port_and_default_workspace_come_from_the_launcher(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "desktop-home"
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(home))
    _install_fake_launcher(monkeypatch, home, hold=0.05)

    assert cli.main([]) == 0

    out = capsys.readouterr().out
    assert "http://127.0.0.1:8765/" in out
    assert str(home / "workspace") in out


def test_stale_ready_from_previous_run_is_not_reported(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    _write_ready(home, status="ready", url="http://127.0.0.1:1111/", updated_at="old", started_at="old")
    _install_fake_launcher(monkeypatch, home)

    assert cli.main(_start_args(home, workspace)) == 0

    out = capsys.readouterr().out
    assert out.count("已就绪") == 1
    assert "http://127.0.0.1:1111/" not in out
    assert "已就绪，请打开: " + READY in out


@pytest.mark.parametrize("flag", ["--plan", "--status", "--stop", "--help"])
def test_machine_flags_pass_through_untouched(env, monkeypatch, capsys, flag):
    calls = _install_fake_launcher(monkeypatch, Path("unused"), writes_ready=False, hold=0.0, code=7)

    code = cli.main([flag])

    assert code == 7
    assert calls == [[flag]]
    assert "Partner 正在启动" not in capsys.readouterr().out


def test_version_prints_package_version_without_starting(env, monkeypatch, capsys):
    calls = _install_fake_launcher(monkeypatch, Path("unused"), writes_ready=False, hold=0.0)
    from partner import __version__

    assert cli.main(["--version"]) == 0

    assert capsys.readouterr().out.strip() == f"partner-research {__version__}"
    assert calls == []


def test_invalid_mode_is_left_to_the_launcher_error_contract(env, tmp_path, monkeypatch, capsys):
    calls = _install_fake_launcher(monkeypatch, tmp_path / "home", writes_ready=False, hold=0.0, code=64)

    assert cli.main(["--mode", "remote"]) == 64

    assert calls == [["--mode", "remote"]]
    assert "Partner 正在启动" not in capsys.readouterr().out


def test_port_in_use_prints_retry_hint(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    _install_fake_launcher(monkeypatch, home, writes_ready=False, hold=0.0, code=cli.EXIT_PORT_IN_USE)

    assert cli.main(_start_args(home, workspace)) == cli.EXIT_PORT_IN_USE

    err = capsys.readouterr().err
    assert "端口 18999 已被占用" in err
    assert "partner --port 19000" in err


def test_generic_failure_points_at_the_log_dir(env, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    _install_fake_launcher(monkeypatch, home, writes_ready=False, hold=0.0, code=4)

    assert cli.main(_start_args(home, workspace)) == 4

    err = capsys.readouterr().err
    assert "启动失败（退出码 4）" in err
    assert str(workspace / "logs") in err


def test_watch_ready_reports_failed_and_times_out(env, monkeypatch, capsys, tmp_path):
    ready = tmp_path / "ready.json"
    ready.write_text(json.dumps({"status": "failed", "updated_at": "t2", "error": "boom"}), encoding="utf-8")
    baseline = ("", "", "", 0)
    cli._watch_ready(str(ready), READY, baseline, threading.Event(), poll=0.01, timeout=1.0)
    assert "已就绪" not in capsys.readouterr().out

    # No ready file at all: the watcher gives up quietly after the timeout.
    done = threading.Event()
    started = time.monotonic()
    cli._watch_ready(str(tmp_path / "missing.json"), READY, baseline, done, poll=0.01, timeout=0.05)
    assert time.monotonic() - started < 2.0
    assert "已就绪" not in capsys.readouterr().out


def test_emit_survives_a_non_utf8_stream():
    class AsciiStream:
        encoding = "ascii"

        def __init__(self) -> None:
            self.chunks: list[str] = []

        def write(self, text: str) -> None:
            text.encode("ascii")  # behave like a legacy cp1252/ascii console
            self.chunks.append(text)

        def flush(self) -> None:
            pass

    stream = AsciiStream()
    cli._emit("Partner 已就绪", stream=stream)
    assert stream.chunks
    assert "Partner" in "".join(stream.chunks)
