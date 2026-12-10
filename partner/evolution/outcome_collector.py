"""Collect a real business outcome after a candidate is applied to production.

The apply handler runs *inside* the executor Job, so it cannot restart the
executor to load the patched code (that would kill the Job collecting the
outcome).  Instead it schedules this collector as a detached process:

1. wait until the current Job is terminal (poll the workspace job file);
2. run the deterministic benchmark fast suite against the patched production
   code (fresh subprocess, no service restart needed);
3. write the scorecard/report into the candidate's apply.json receipt.

This replaces the operator-asserted business_delta (and the fragile "restart
executor then run a generic turn" step) with a machine-collected benchmark
outcome that is reproducible and comparable across candidates.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MESSAGE = "读取工作区根目录，列出前 3 个条目并保存成 JSON 文件，然后用一句话总结。"
TERMINAL = {"completed", "failed", "cancelled"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _job_status(workspace: str, job_id: str) -> str:
    path = Path(workspace) / "state" / "application" / "jobs" / f"{job_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("status") or "")


def _wait_job_terminal(workspace: str, job_id: str, timeout: float) -> str:
    deadline = time.time() + max(1.0, timeout)
    while time.time() < deadline:
        status = _job_status(workspace, job_id)
        if status in TERMINAL:
            return status
        time.sleep(3)
    return _job_status(workspace, job_id)


def run_benchmark_outcome(workspace: str, candidate_id: str) -> Dict[str, Any]:
    """Run the benchmark fast suite in the production repo (patched code)."""

    started = time.time()
    out_dir = (Path(workspace).expanduser() / "state" / "evolution" / "applied"
               / candidate_id / "benchmark" / "outcome")
    command = [sys.executable, str(REPO_ROOT / "benchmark" / "runners" / "run_suite.py"),
               "--fast", "--out", str(out_dir)]
    try:
        proc = subprocess.run(command, cwd=str(REPO_ROOT), capture_output=True,
                              text=True, timeout=300)
        report_path = out_dir / "report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        from benchmark.rsi import gates

        ok, reason = gates.fast_suite_passed(report) if report else (False, "no benchmark report")
        return {"ok": bool(ok and proc.returncode == 0),
                "reason": "" if ok and proc.returncode == 0 else (reason or (proc.stderr or "")[-300:]),
                "seconds": round(time.time() - started, 2),
                "summary": report.get("summary") or {},
                "task_ids": [str(row.get("task_id")) for row in report.get("tasks") or []],
                "report": str(report_path),
                "exit_code": proc.returncode}
    except Exception as exc:  # noqa: BLE001 - outcome failure is recorded, not raised
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:400],
                "seconds": round(time.time() - started, 2),
                "summary": {}, "task_ids": [], "report": ""}


def _http(method: str, url: str, *, body: dict | None = None,
          cookie: str = "", csrf: str = "", timeout: float = 30.0) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if cookie:
        request.add_header("Cookie", cookie)
    if csrf:
        request.add_header("X-CSRF", csrf)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def run_business_turn(workspace: str, message: str, *, timeout: float = 300.0) -> Dict[str, Any]:
    """Issue one real web turn and return its bubble/artifact measurement."""

    base = "http://127.0.0.1:8765"
    session = _http("GET", base + "/api/session")
    cookie = ""
    # Flask session cookie comes back in Set-Cookie; urllib hides headers, so
    # re-issue with a cookie jar via http.cookiejar for correctness.
    import http.cookiejar

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method: str, path: str, body: dict | None = None) -> Any:
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode() if body is not None else None,
            method=method)
        request.add_header("Content-Type", "application/json")
        token = session.get("csrf_token") or ""
        if token:
            request.add_header("X-CSRF", token)
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode() or "{}")

    session = call("GET", "/api/session")
    started = time.time()
    turn = call("POST", "/api/turn", {"message": message})
    job_id = str(turn.get("job_id") or "")
    conversation_id = str(turn.get("conversation_id") or "")
    deadline = time.time() + timeout
    status = ""
    while time.time() < deadline:
        status = _job_status(workspace, job_id)
        if status in TERMINAL:
            break
        time.sleep(3)
    bubble = call("GET", f"/api/chat/{conversation_id}") if conversation_id else {}
    messages = [m for m in (bubble.get("messages") or [])
                if isinstance(m, dict) and m.get("role") == "assistant"]
    last = messages[-1] if messages else {}
    artifacts = last.get("artifacts") or (last.get("extra") or {}).get("artifacts") or []
    return {
        "status": "completed" if status == "completed" else status or "timeout",
        "job_id": job_id,
        "conversation_id": conversation_id,
        "seconds": round(time.time() - started, 2),
        "artifacts": [str(a.get("name") or "") for a in artifacts],
        "message_head": str(last.get("text") or "")[:300],
    }


def _restart_services() -> Dict[str, Any]:
    results = {}
    for script in ("partner_stop.sh", "partner_start.sh"):
        path = REPO_ROOT / "scripts" / "runtime" / script
        proc = subprocess.run(["bash", str(path)], capture_output=True, text=True,
                              timeout=120, cwd=str(REPO_ROOT))
        results[script] = {"ok": proc.returncode == 0,
                           "tail": ((proc.stdout or "") + (proc.stderr or ""))[-500:]}
    return results


def _write_outcome(receipt_path: Path, business: Dict[str, Any]) -> None:
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        receipt = {}
    receipt["business"] = business
    receipt["business_collected_at"] = _now()
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")


def collect_business_outcome(workspace: str, candidate_id: str, *,
                             job_id: str = "",
                             message: str = DEFAULT_MESSAGE,
                             wait_job_seconds: float = 240.0,
                             turn_timeout: float = 300.0,
                             benchmark_runner: Any = None) -> Dict[str, Any]:
    """Detached collector body: wait for the Job, then run the benchmark gate."""

    del message, turn_timeout  # kept for CLI compatibility; benchmark mode ignores them
    receipt_path = Path(workspace) / "state" / "evolution" / "applied" / candidate_id / "apply.json"
    business: Dict[str, Any] = {
        "kind": "benchmark",
        "status": "failed",
        "job_id": job_id,
        "wait_job_status": "",
        "benchmark": {},
        "error": "",
    }
    try:
        if job_id:
            business["wait_job_status"] = _wait_job_terminal(workspace, job_id, wait_job_seconds)
        runner = benchmark_runner or run_benchmark_outcome
        result = runner(workspace, candidate_id)
        business["benchmark"] = result
        business["scorecard"] = result.get("summary") or {}
        business["status"] = "completed" if result.get("ok") else "failed"
    except Exception as exc:  # noqa: BLE001 - outcome collection is best effort
        business["error"] = f"{type(exc).__name__}: {exc}"[:500]
    _write_outcome(receipt_path, business)
    return business


def schedule_business_outcome(workspace: str, candidate_id: str, *, job_id: str = "",
                              message: str = DEFAULT_MESSAGE, delay: float = 0.0) -> Dict[str, Any]:
    """Schedule the detached collector; returns the scheduler receipt."""

    del delay
    log_path = (Path(workspace) / "state" / "evolution" / "applied" / candidate_id
                / "business_collector.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable,
               str(REPO_ROOT / "scripts" / "runtime" / "collect_apply_outcome.py"),
               "--workspace", str(workspace), "--candidate", candidate_id,
               "--message", message]
    if job_id:
        command += ["--job-id", job_id]
    with open(log_path, "ab") as log_handle:
        process = subprocess.Popen(command, cwd=str(REPO_ROOT), stdout=log_handle,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    return {"scheduled": True, "pid": process.pid, "log": str(log_path),
            "candidate_id": candidate_id}


__all__ = ["DEFAULT_MESSAGE", "collect_business_outcome", "run_benchmark_outcome",
           "run_business_turn", "schedule_business_outcome"]
