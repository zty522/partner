#!/usr/bin/env python3
"""Execution process entry point.

Runs one executor process that owns a small pool of concurrent Job workers.
The web console is a separate process, so restarting the UI never interrupts a
running Job, and restarting the executor never interrupts the UI.
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
from pathlib import Path


def _default_workspace() -> str:
    env = os.environ.get("PARTNER_WORKSPACE", "").strip()
    if env:
        return env
    return str(Path.home() / "partner_workspace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Partner executor process.")
    parser.add_argument("--workspace", default=_default_workspace(),
                        help="workspace root (default: $PARTNER_WORKSPACE or ~/partner_workspace)")
    parser.add_argument("--concurrency", type=int, default=None,
                        help="concurrent workers (default: config/env, else 2)")
    parser.add_argument("--poll-seconds", type=float, default=1.0,
                        help="queue poll interval (default: 1.0)")
    args = parser.parse_args(argv)

    from partner.boot.composer import ensure_installed

    ensure_installed()

    from partner.runtime.executor import Executor

    executor = Executor(
        args.workspace,
        concurrency=args.concurrency,
        poll_seconds=args.poll_seconds,
    )
    stop_event = threading.Event()

    def _handle(_signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    status = executor.start()
    print("executor started: " + str({k: status[k] for k in ("concurrency", "poll_seconds")}),
          flush=True)
    from partner.web.executor import start_stale_recovery_thread

    start_stale_recovery_thread(args.workspace, stop_event=stop_event)
    try:
        while not stop_event.is_set():
            time.sleep(0.5)
    finally:
        print("executor stopping", flush=True)
        executor.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
