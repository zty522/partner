"""Console entry point for the ``partner`` command (GitHub command-line install).

The launch contract stays in :mod:`partner.desktop.launcher`; this module only
adds what a fresh command-line install needs on top of it:

* a short, human-readable banner with the URL to open (the launcher itself is
  silent on success and only logs to ``<workspace>/logs/launcher.log``);
* a one-line "ready" notice once ``run/ready.json`` reports ``status=ready``;
* ``--version`` and a fallback error hint (port in use, log directory).

Machine-readable subcommands (``--plan`` / ``--status`` / ``--stop``) and
``--help`` are passed straight through to the launcher so their JSON output and
exit codes stay byte-for-byte identical to ``python -m partner.desktop``.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .launcher import (
    DEFAULT_PORT,
    EXIT_OK,
    EXIT_PORT_IN_USE,
    DesktopLaunchError,
    plan_launch,
    read_ready,
)
from .launcher import main as launcher_main
from .paths import DesktopPathError

#: How often the banner watcher polls ``run/ready.json``.
READY_POLL_SECONDS = 0.5
#: Give up watching for "ready" after this long (health timeout defaults to 45s).
READY_WATCH_TIMEOUT = 90.0

_PREVIEW_PARSER = argparse.ArgumentParser(add_help=False)
_PREVIEW_PARSER.add_argument("--workspace", default="")
_PREVIEW_PARSER.add_argument("--home", default="")
_PREVIEW_PARSER.add_argument("--port", type=int, default=None)
_PREVIEW_PARSER.add_argument("--host", default="127.0.0.1")
_PREVIEW_PARSER.add_argument("--mode", default="local")

_PASSTHROUGH_FLAGS = ("--plan", "--status", "--stop")


def _emit(text: str, stream: Any = None) -> None:
    """Print one line, degrading gracefully if the stream cannot encode it.

    Redirected streams on non-UTF-8 Windows consoles can be cp1252; the banner
    is Chinese, so fall back to a replacement-encoded line instead of crashing
    the startup path over a cosmetic message.
    """

    out = sys.stdout if stream is None else stream
    try:
        print(text, file=out, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(out, "encoding", None) or "utf-8"
        safe = text.encode(encoding, "replace").decode(encoding, "replace")
        out.write(safe + "\n")
        out.flush()


def _ready_signature(ready: Mapping[str, Any]) -> tuple[str, str, str, int]:
    """Identity of a ready-file snapshot, used to ignore a stale previous run."""

    try:
        pid = int(ready.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return (
        str(ready.get("status") or ""),
        str(ready.get("updated_at") or ""),
        str(ready.get("started_at") or ""),
        pid,
    )


def _watch_ready(
    ready_file: str,
    fallback_url: str,
    baseline: Optional[tuple[str, str, str, int]],
    done: threading.Event,
    *,
    poll: Optional[float] = None,
    timeout: Optional[float] = None,
) -> None:
    """Print the ready line while the launcher is blocked in ``run()``.

    ``baseline`` is the ready file *before* this launch started: a ``ready``
    snapshot equal to it belongs to an earlier run and is ignored until the
    launcher rewrites the file.
    """

    interval = READY_POLL_SECONDS if poll is None else poll
    budget = READY_WATCH_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + budget
    while not done.is_set() and time.monotonic() < deadline:
        ready = read_ready(ready_file)
        if ready and _ready_signature(ready) != baseline:
            status = str(ready.get("status") or "")
            if status == "ready":
                url = str(ready.get("url") or fallback_url)
                _emit(f"已就绪，请打开: {url}")
                return
            if status == "failed":
                # The launcher prints the machine-readable failure and the
                # CLI adds a human hint once it returns.
                return
        done.wait(interval)


def _api_config_file(workspace: str) -> Path:
    return Path(workspace) / "config" / "api.json"


def _print_banner(plan: Any, api_config: Path) -> None:
    _emit("Partner 正在启动…")
    _emit(f"  工作区: {plan.workspace}")
    _emit(f"  访问地址: {plan.url}")
    if not api_config.is_file():
        _emit("  首次使用：打开页面后，在输入框旁点「API 设置」填写 base_url、model 与 API Key。")
    _emit("  按 Ctrl+C 停止；另开终端可用 partner --status 查看状态。")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entry point for the ``partner`` console script."""

    args = list(sys.argv[1:] if argv is None else argv)

    # --help / machine-readable subcommands: the launcher is the source of truth.
    if any(arg in ("-h", "--help") or arg in _PASSTHROUGH_FLAGS for arg in args):
        return launcher_main(args)

    if "--version" in args:
        from partner import __version__

        _emit(f"partner-research {__version__}")
        return 0

    preview, _unknown = _PREVIEW_PARSER.parse_known_args(args)
    try:
        plan = plan_launch(
            home=preview.home or None,
            workspace=preview.workspace or None,
            port=preview.port,
            host=preview.host,
            mode=preview.mode,
        )
    except (DesktopLaunchError, DesktopPathError):
        # Let the launcher print its JSON error and return EXIT_USAGE (64).
        return launcher_main(args)

    api_config = _api_config_file(plan.workspace)
    _print_banner(plan, api_config)

    baseline = _ready_signature(read_ready(plan.ready_file)) if plan.ready_file else None
    done = threading.Event()
    watcher = threading.Thread(
        target=_watch_ready,
        args=(plan.ready_file, plan.url, baseline or None, done),
        name="partner-ready-watcher",
        daemon=True,
    )
    watcher.start()
    try:
        code = launcher_main(args)
    finally:
        done.set()
        watcher.join(2.0)

    if code != EXIT_OK:
        if code == EXIT_PORT_IN_USE:
            _emit(
                f"端口 {plan.port} 已被占用；可换一个端口重试，例如: partner --port {plan.port + 1}",
                sys.stderr,
            )
        elif code != EXIT_PORT_IN_USE:
            _emit(f"启动失败（退出码 {code}）；日志目录: {plan.log_dir}", sys.stderr)
    return int(code)


__all__ = ["READY_POLL_SECONDS", "READY_WATCH_TIMEOUT", "main"]
