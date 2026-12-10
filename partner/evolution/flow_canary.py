"""Behavioural canary for Event Flow candidates.

A flow candidate is only credible if it actually completes a fixed scenario, not
just passes structural validation.  This module installs the candidate flow into
an isolated definitions directory (``PARTNER_FLOWS_DIR``), starts a temporary
partner web+executor with a scenario workspace, submits the scenario prompt, and
records baseline vs candidate receipts.

It is deliberately independent from the benchmark wrapper: the canary scenario
is a repo-local fixture, and the runner uses only the public HTTP entry.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "benchmark" / "flow_canary" / "scenarios"
CANARY_STATE_REL = Path("state") / "evolution" / "canary"
MAX_RECEIPT_CHARS = 4000


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def load_scenario(scenario_id: str) -> Dict[str, Any]:
    directory = SCENARIOS_DIR / scenario_id
    path = directory / "scenario.json"
    if not path.is_file():
        raise FileNotFoundError(f"canary scenario not found: {scenario_id}")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["_dir"] = str(directory)
    return data


def scenario_for_flow(flow_name: str) -> Optional[str]:
    for scenario_id in list_scenarios():
        try:
            scenario = load_scenario(scenario_id)
        except (OSError, ValueError):
            continue
        if str(scenario.get("flow") or "") == str(flow_name):
            return scenario_id
    return None


def list_scenarios() -> List[str]:
    if not SCENARIOS_DIR.is_dir():
        return []
    return sorted(path.parent.name for path in SCENARIOS_DIR.glob("*/scenario.json"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def install_candidate_flow(repo_root: str | Path, document: Dict[str, Any],
                           destination: str | Path) -> Dict[str, Any]:
    """Copy the definitions tree and activate the candidate flow in it."""

    from partner.kernel.ports import flow_candidate_files, flow_candidate_validate

    root = Path(repo_root).expanduser().resolve()
    dest = Path(destination).expanduser().resolve()
    validation = flow_candidate_validate(document, repo_root=root)
    if not validation.get("ok"):
        return {"ok": False, "validation": validation}
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(root / "partner" / "event_flows" / "definitions", dest)
    files = flow_candidate_files(document, repo_root=root)
    prefix = "partner/event_flows/definitions/"
    for rel, text in files.items():
        target = dest / rel[len(prefix):] if rel.startswith(prefix) else dest / Path(rel).name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return {"ok": True, "validation": validation, "definitions_dir": str(dest),
            "files": sorted(files)}


def _http_json(method: str, url: str, data: Optional[dict], headers: Optional[dict],
               jar: CookieJar, timeout: float = 60.0) -> Any:
    request = urllib.request.Request(
        url, data=json.dumps(data).encode("utf-8") if data is not None else None,
        headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    with opener.open(request, timeout=float(timeout)) as response:
        return json.loads(response.read().decode("utf-8"))


def run_partner_scenario(repo_root: str | Path, scenario: Dict[str, Any], *,
                         workspace: str | Path,
                         flows_dir: str | Path | None = None,
                         timeout_seconds: float = 600.0,
                         poll_interval: float = 2.0) -> Dict[str, Any]:
    """Run one scenario through a temporary partner entry; return a receipt."""

    root = Path(repo_root).expanduser().resolve()
    ws = Path(workspace).expanduser().resolve()
    scenario_dir = Path(str(scenario.get("_dir") or ""))
    prompt = (scenario_dir / str(scenario.get("prompt_file") or "prompt.txt")).read_text(encoding="utf-8")
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    if flows_dir:
        env["PARTNER_FLOWS_DIR"] = str(Path(flows_dir).expanduser().resolve())
    log_path = ws / "canary_partner.log"
    log_handle = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "scripts/runtime/run_partner_web.py", "--workspace", str(ws),
         "--port", str(port), "--with-executor"],
        cwd=str(root), stdout=log_handle, stderr=subprocess.STDOUT, env=env,
        start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    jar = CookieJar()
    started = time.time()
    try:
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base + "/healthz", timeout=3) as response:
                    if response.status == 200:
                        break
            except Exception:  # noqa: BLE001
                time.sleep(1)
        else:
            return {"ok": False, "phase": "startup", "error": "partner web did not start",
                    "seconds": round(time.time() - started, 2), "log": str(log_path)}
        origin = {"Origin": base, "Referer": base + "/"}
        session = _http_json("GET", base + "/api/session", None, origin, jar)
        csrf = str(session.get("csrf_token") or "")
        headers = dict(origin)
        headers["X-CSRF"] = csrf
        headers["Content-Type"] = "application/json"
        submitted = _http_json("POST", base + "/api/turn",
                               {"message": prompt}, headers, jar)
        conversation = str(submitted.get("conversation_id") or "")
        message_id = str(submitted.get("message_id") or "")
        job_id = str(submitted.get("job_id") or "")
        if not conversation:
            return {"ok": False, "phase": "submit", "error": "no conversation", "seconds": 0}
        terminal: Dict[str, Any] = {}
        deadline = time.time() + float(timeout_seconds)
        while time.time() < deadline:
            try:
                chat = _http_json("GET", base + f"/api/chat/{conversation}", None, origin, jar)
            except Exception:  # noqa: BLE001 - transient read timeout: keep polling
                time.sleep(max(1.0, poll_interval))
                continue
            rows = [row for row in chat.get("messages") or []
                    if isinstance(row, dict) and row.get("message_id") == message_id]
            if rows and str(rows[0].get("status") or "") in {"done", "error", "failed"}:
                terminal = rows[0]
                break
            time.sleep(max(0.5, poll_interval))
        status = str(terminal.get("status") or "timeout")
        elapsed = round(time.time() - started, 2)
        job = {}
        job_path = ws / "state" / "application" / "jobs" / f"{job_id}.json"
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            job = {}
        scenario_expect = scenario.get("expect") if isinstance(scenario.get("expect"), dict) else {}
        expected_files = [str(value) for value in scenario_expect.get("files") or []]
        missing_files = [name for name in expected_files if not (ws / name).is_file()]
        message = str(terminal.get("text") or "")
        required_substrings = [str(value) for value in scenario_expect.get("message_contains") or []]
        missing_substrings = [value for value in required_substrings if value not in message]
        expected_status = str(scenario_expect.get("status") or "done")
        ok = (status == expected_status and not missing_files and not missing_substrings)
        return {
            "ok": ok,
            "phase": "completed",
            "status": status,
            "job_id": job_id,
            "conversation_id": conversation,
            "flow_type": str(job.get("flow_type") or ""),
            "flow_version": str(job.get("definition_version") or ""),
            "seconds": elapsed,
            "message_chars": len(message),
            "message_tail": message[-MAX_RECEIPT_CHARS:],
            "missing_files": missing_files,
            "missing_substrings": missing_substrings,
            "log": str(log_path),
        }
    except Exception as exc:  # noqa: BLE001 - canary failure is data
        return {"ok": False, "phase": "error", "error": f"{type(exc).__name__}: {exc}",
                "seconds": round(time.time() - started, 2), "log": str(log_path)}
    finally:
        log_handle.close()
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:  # noqa: BLE001
                pass


def evaluate_flow_candidate(repo_root: str | Path, document: Dict[str, Any], *,
                            scenario_id: str = "research_brief_papers",
                            workspace_root: str | Path,
                            config_source: str | Path | None = None,
                            timeout_seconds: float = 600.0,
                            runner=None) -> Dict[str, Any]:
    """Run baseline + candidate canary, compare and write a receipt."""

    root = Path(repo_root).expanduser().resolve()
    run_root = Path(workspace_root).expanduser() / CANARY_STATE_REL / str(
        __import__("uuid").uuid4().hex[:12])
    run_root.mkdir(parents=True, exist_ok=True)
    scenario = load_scenario(scenario_id)
    fixture = Path(scenario["_dir"]) / str(scenario.get("workspace") or "workspace")
    config_source = Path(config_source).expanduser() if config_source else None

    def _prepare(name: str) -> Path:
        ws = run_root / name / "workspace"
        shutil.copytree(fixture, ws)
        if config_source and (config_source / "config").is_dir():
            shutil.copytree(config_source / "config", ws / "config", dirs_exist_ok=True)
        return ws

    run = runner or run_partner_scenario
    baseline_ws = _prepare("baseline")
    candidate_ws = _prepare("candidate")
    candidate_defs = install_candidate_flow(root, document, run_root / "candidate_defs")
    if not candidate_defs.get("ok"):
        receipt = {"ok": False, "decision": "rejected",
                   "validation": candidate_defs.get("validation") or {},
                   "reason": "candidate flow failed validation"}
        (run_root / "canary.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        return receipt
    baseline = run(root, scenario, workspace=baseline_ws, flows_dir=None,
                   timeout_seconds=timeout_seconds)
    candidate = run(root, scenario, workspace=candidate_ws,
                    flows_dir=candidate_defs["definitions_dir"],
                    timeout_seconds=timeout_seconds)
    baseline_ok = bool(baseline.get("ok"))
    candidate_ok = bool(candidate.get("ok"))
    baseline_seconds = float(baseline.get("seconds") or 0.0)
    candidate_seconds = float(candidate.get("seconds") or 0.0)
    speedup = (round((baseline_seconds - candidate_seconds) / baseline_seconds, 4)
               if baseline_seconds > 0 else 0.0)
    improved = candidate_ok and baseline_ok and candidate_seconds <= baseline_seconds
    decision = ("promoted" if improved else "rejected" if not candidate_ok else "inconclusive")
    receipt = {
        "ok": candidate_ok,
        "decision": decision,
        "scenario": scenario_id,
        "candidate": candidate_defs["validation"],
        "baseline": baseline,
        "candidate_run": candidate,
        "speedup_ratio": speedup,
        "baseline_ok": baseline_ok,
        "candidate_ok": candidate_ok,
        "evidence_refs": [str(run_root / "canary.json"), str(candidate_defs["definitions_dir"])],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (run_root / "canary.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    return receipt


__all__ = ["CANARY_STATE_REL", "SCENARIOS_DIR", "evaluate_flow_candidate",
           "install_candidate_flow", "list_scenarios", "load_scenario",
           "run_partner_scenario", "scenario_for_flow"]
