#!/usr/bin/env python3
"""Research-only live e2e probe for Partner's ``POST /api/turn``.

The probe always uses a newly-created temporary workspace and an ephemeral
loopback port. It never reads or writes the normal production workspace. By
default the web process has no in-process executor, so the safe assertion is
that a turn is accepted and queued. ``--with-executor`` is opt-in and results
are recorded as observed (including model/config failures), not normalized.

Evidence is written beneath ``docs-local/evidence/20261222-round2`` unless a
different output directory is supplied. This directory is local-only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / "docs-local/evidence/20261222-round2"
_COOKIE = ""
SOURCES = [
    ROOT / "scripts/runtime/run_partner_web.py",
    ROOT / "partner/web/app.py",
    ROOT / "partner/web/turn.py",
]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request_json(url: str, *, method: str = "GET", payload: dict | None = None,
                 headers: dict[str, str] | None = None) -> tuple[int, dict | str]:
    global _COOKIE
    body = None
    request_headers = dict(headers or {})
    if _COOKIE:
        request_headers.setdefault("Cookie", _COOKIE)
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=body, method=method, headers=request_headers), timeout=10) as response:
            cookie = response.headers.get("Set-Cookie", "")
            if cookie:
                _COOKIE = cookie.split(";", 1)[0]
            raw = response.read().decode("utf-8", errors="replace")
            try:
                return response.status, json.loads(raw)
            except json.JSONDecodeError:
                return response.status, raw
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            value: dict | str = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        return exc.code, value
    except URLError as exc:
        return 0, f"{type(exc.reason).__name__}: {exc.reason}"


def source_log() -> list[dict[str, object]]:
    rows = []
    for path in SOURCES:
        data = path.read_bytes()
        rows.append({
            "path": str(path.relative_to(ROOT)),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "mtime_ns": path.stat().st_mtime_ns,
        })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--message", default="research e2e: hello")
    parser.add_argument("--with-executor", action="store_true")
    parser.add_argument("--startup-timeout", type=float, default=20.0)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    port = free_port()
    result: dict[str, object] = {
        "started_at": started,
        "command": "research_api_turn_e2e.py",
        "repo_root": str(ROOT),
        "evidence_dir": str(args.output_dir),
        "temp_workspace": None,
        "port": port,
        "executor_requested": args.with_executor,
        "source_files": source_log(),
        "observations": [],
    }

    with tempfile.TemporaryDirectory(prefix="partner-api-turn-e2e-") as workspace:
        workspace_path = Path(workspace)
        result["temp_workspace"] = str(workspace_path)
        env = os.environ.copy()
        env.update({"PARTNER_WORKSPACE": str(workspace_path), "PARTNER_WEB_LOCAL_AUTOLOGIN": "1",
                    "PYTHONPATH": str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")})
        command = [sys.executable, str(ROOT / "scripts/runtime/run_partner_web.py"),
                   "--workspace", str(workspace_path), "--host", "127.0.0.1", "--port", str(port)]
        if args.with_executor:
            command.append("--with-executor")
        log_path = args.output_dir / "server_live.log"
        with log_path.open("w", encoding="utf-8") as log:
            log.write(json.dumps({"event": "source_snapshot", "files": result["source_files"]}, ensure_ascii=False) + "\n")
            log.flush()
            proc = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                    text=True)
            result["pid"] = proc.pid
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + args.startup_timeout
            health = (0, "not attempted")
            while time.monotonic() < deadline:
                health = request_json(base + "/healthz")
                if health[0] == 200:
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            result["observations"].append({"step": "healthz", "status": health[0], "body": health[1]})
            if health[0] == 200:
                session_status, session = request_json(base + "/api/session")
                result["observations"].append({"step": "session", "status": session_status, "body": session})
                csrf = session.get("csrf_token") if isinstance(session, dict) else None
                headers = {"X-CSRF": csrf} if csrf else {}
                turn_status, turn = request_json(base + "/api/turn", method="POST",
                                                 payload={"message": args.message}, headers=headers)
                result["observations"].append({"step": "turn", "status": turn_status, "body": turn})
            else:
                result["observations"].append({"step": "turn", "status": "skipped",
                                               "reason": "server did not become healthy"})
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            result["process_returncode"] = proc.returncode
        result["workspace_entries_after_run"] = sorted(p.name for p in workspace_path.iterdir())

    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    (args.output_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
