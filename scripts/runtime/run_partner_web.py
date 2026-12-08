#!/usr/bin/env python3
"""Start the loopback Partner Observatory (HTTP API + in-process Job executor).

The web process now owns Job execution: it starts ``runtime.web_worker_count``
(or 2) ``EventWorker`` threads against the shared queue, so no external
``run_instance_native_runtime.py`` / ``shared_worker`` processes are needed.
Pass ``--no-executor`` to fall back to the old external-worker mode.
"""
from __future__ import annotations

import argparse
import atexit
import os
import signal
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Partner web observatory")
    parser.add_argument("--workspace", default=os.environ.get(
        "PARTNER_WORKSPACE", "~/partner_workspace"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-executor", action="store_true",
                        help="disable in-process Job execution (external worker mode)")
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("This launcher only binds to loopback")
    workspace = str(Path(args.workspace).expanduser().resolve())
    os.environ["PARTNER_WEB_LOCAL_AUTOLOGIN"] = "1"
    os.environ["PARTNER_WORKSPACE"] = workspace
    if args.no_executor:
        os.environ["PARTNER_WEB_WORKER_COUNT"] = "0"

    from partner.web.app import create_app
    from partner.web.executor import WebExecutor

    app = create_app(workspace_root=workspace)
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
    print("\nPartner Observatory 已准备好", flush=True)
    print("访问地址：" + url, flush=True)
    print(f"Job 执行器：web 进程内 {executor.worker_count} 个 worker"
          + ("（已禁用，外部 worker 模式）" if executor.worker_count == 0 else ""),
          flush=True)
    print("已启用 loopback 本机会话；不生成或打印访问凭据。\n", flush=True)
    try:
        app.run(host=args.host, port=args.port, debug=False)
    finally:
        executor.stop()


if __name__ == "__main__":
    main()
