#!/usr/bin/env python3
"""Start the loopback Partner web console (HTTP API + static UI only).

Since 2026-12-08 the web process is a *front end*: it serves the chat/workbench
UI and the JSON API, but it does **not** execute Jobs.  Job execution lives in a
separate, supervised worker process (``scripts/runtime/run_instance_native_runtime.py``
plus ``python -m partner.runtime.shared_worker``), so restarting or closing the
web console never interrupts running work.

Pass ``--with-executor`` to fall back to the old single-process layout where the
web process runs in-process ``EventWorker`` threads as well.
"""
from __future__ import annotations

import argparse
import atexit
import os
import signal
from pathlib import Path


def main() -> None:
    from partner.boot.composer import ensure_installed as _ensure_composition_root

    _ensure_composition_root()
    parser = argparse.ArgumentParser(description="Partner web console")
    parser.add_argument("--workspace", default=os.environ.get(
        "PARTNER_WORKSPACE", "~/partner_workspace"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--with-executor", action="store_true",
                        help="also run the in-process Job executor (single-process fallback)")
    # Kept for compatibility with older launchers: no executor is the default now.
    parser.add_argument("--no-executor", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("This launcher only binds to loopback")
    workspace = str(Path(args.workspace).expanduser().resolve())
    os.environ["PARTNER_WEB_LOCAL_AUTOLOGIN"] = "1"
    os.environ["PARTNER_WORKSPACE"] = workspace
    if not args.with_executor:
        os.environ["PARTNER_WEB_WORKER_COUNT"] = "0"

    from partner.web.app import create_app

    app = create_app(workspace_root=workspace)

    executor = None
    if args.with_executor:
        from partner.web.executor import WebExecutor
        executor = WebExecutor(workspace)
        executor.start()
        atexit.register(executor.stop)

        def _graceful(signum, _frame) -> None:
            executor.stop()
            raise SystemExit(0)

        for signame in ("SIGTERM", "SIGINT"):
            handler = getattr(signal, signame, None)
            if handler is not None:
                try:
                    signal.signal(handler, _graceful)
                except (ValueError, OSError):  # not the main thread / unsupported
                    pass

    url = f"http://{args.host}:{args.port}/"
    print("\nPartner web console 已准备好", flush=True)
    print("访问地址：" + url, flush=True)
    if executor is None:
        print("Job 执行器：外部 worker 进程（网页重启不影响正在跑的工作）", flush=True)
    else:
        print(f"Job 执行器：web 进程内 {executor.worker_count} 个 worker（单进程回退模式）",
              flush=True)
    print("已启用 loopback 本机会话；不生成或打印访问凭据。\n", flush=True)
    try:
        app.run(host=args.host, port=args.port, debug=False)
    finally:
        if executor is not None:
            executor.stop()


if __name__ == "__main__":
    main()
