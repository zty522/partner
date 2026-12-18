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
import re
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


def scenarios_for_flow(flow_name: str) -> List[str]:
    found: List[str] = []
    for scenario_id in list_scenarios():
        try:
            scenario = load_scenario(scenario_id)
        except (OSError, ValueError):
            continue
        if str(scenario.get("flow") or "") == str(flow_name):
            found.append(scenario_id)
    return found


def scenario_for_flow(flow_name: str) -> Optional[str]:
    found = scenarios_for_flow(flow_name)
    return found[0] if found else None


def list_scenarios() -> List[str]:
    if not SCENARIOS_DIR.is_dir():
        return []
    return sorted(path.parent.name for path in SCENARIOS_DIR.glob("*/scenario.json"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _median(values: List[float]) -> float:
    values = sorted(float(value) for value in values)
    if not values:
        return 0.0
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def _find_workspace_file(workspace: Path, name: str) -> Path | None:
    direct = workspace / name
    if direct.is_file():
        return direct
    try:
        for path in workspace.rglob(name):
            if path.is_file():
                return path
    except OSError:
        return None
    return None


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


def _evaluate_quality(workspace: Path, message: str, scenario_expect: Dict[str, Any]) -> Dict[str, Any]:
    """Quality-first checks beyond mere completion (correctness/evidence/honesty)."""

    quality = scenario_expect.get("quality") if isinstance(scenario_expect.get("quality"), dict) else {}
    checks: List[Dict[str, Any]] = []
    if quality:
        min_chars = int(quality.get("min_message_chars") or 0)
        if min_chars:
            checks.append({"name": "message_min_chars", "ok": len(message) >= min_chars,
                           "detail": len(message)})
        require_links = int(quality.get("require_links") or 0)
        if require_links:
            links = re.findall(r"\[[^\]]+\]\((https?://[^)]+)\)", message)
            checks.append({"name": "message_required_links", "ok": len(links) >= require_links,
                           "detail": len(links)})
        for needle in quality.get("forbidden_message_substrings") or []:
            checks.append({"name": f"message_forbidden:{needle}", "ok": str(needle) not in message,
                           "detail": str(needle)})
        for name in quality.get("required_sections") or []:
            checks.append({"name": f"section:{name}", "ok": str(name) in message,
                           "detail": str(name)})
    passed = sum(1 for row in checks if row["ok"])
    return {"ok": all(row["ok"] for row in checks) if checks else True,
            "checks": checks, "score": round(passed / len(checks), 4) if checks else 1.0}


def run_partner_scenario(repo_root: str | Path, scenario: Dict[str, Any], *,
                         workspace: str | Path,
                         flows_dir: str | Path | None = None,
                         extra_env: Optional[Dict[str, str]] = None,
                         expected_flow: str | None = None,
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
    env["PARTNER_CANARY_DISABLE_FLOW_SWITCH"] = "1"
    if flows_dir:
        env["PARTNER_FLOWS_DIR"] = str(Path(flows_dir).expanduser().resolve())
    for key, value in (extra_env or {}).items():
        env[str(key)] = str(value)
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
        missing_files = [name for name in expected_files if _find_workspace_file(ws, name) is None]
        files_content = scenario_expect.get("files_content") if isinstance(
            scenario_expect.get("files_content"), dict) else {}
        missing_content: List[str] = []
        for name, needles in files_content.items():
            path = _find_workspace_file(ws, str(name))
            text = path.read_text(encoding="utf-8", errors="replace") if path is not None else ""
            for needle in needles or []:
                if str(needle) not in text:
                    missing_content.append(f"{name}:{needle}")
        forbidden_files = [str(value) for value in scenario_expect.get("forbidden_files") or []]
        present_forbidden = [name for name in forbidden_files if _find_workspace_file(ws, name) is not None]
        message = str(terminal.get("text") or "")
        required_substrings = [str(value) for value in scenario_expect.get("message_contains") or []]
        missing_substrings = [value for value in required_substrings if value not in message]
        expected_status = str(scenario_expect.get("status") or "done")
        expected_flow = str(expected_flow or scenario.get("flow") or "")
        flow_ok = (not expected_flow or str(job.get("flow_type") or "") == expected_flow)
        quality = _evaluate_quality(ws, message, scenario_expect)
        ok = (status == expected_status and flow_ok and quality["ok"] and not missing_files
              and not missing_substrings and not missing_content and not present_forbidden)
        return {
            "ok": ok,
            "phase": "completed",
            "status": status,
            "job_id": job_id,
            "conversation_id": conversation,
            "flow_type": str(job.get("flow_type") or ""),
            "expected_flow": expected_flow,
            "flow_ok": flow_ok,
            "flow_version": str(job.get("definition_version") or ""),
            "seconds": elapsed,
            "message_chars": len(message),
            "message_tail": message[-MAX_RECEIPT_CHARS:],
            "missing_files": missing_files,
            "missing_substrings": missing_substrings,
            "missing_content": missing_content,
            "forbidden_present": present_forbidden,
            "quality": quality,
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


def evaluate_flow_ab(repo_root: str | Path, scenario_id: str = "quick_action_listing", *,
                     flow_a: str, flow_b: str,
                     scenario_ids: Optional[List[str]] = None,
                     workspace_root: str | Path,
                     config_source: str | Path | None = None,
                     timeout_seconds: float = 600.0,
                     attempts: int = 1,
                     runner=None) -> Dict[str, Any]:
    """Run the same scenarios through two forced flows and compare quality-first."""

    root = Path(repo_root).expanduser().resolve()
    run_root = Path(workspace_root).expanduser() / CANARY_STATE_REL / (
        "ab_" + str(__import__("uuid").uuid4().hex[:12]))
    run_root.mkdir(parents=True, exist_ok=True)
    selected = list(scenario_ids or [scenario_id])
    config_source_path = Path(config_source).expanduser() if config_source else None
    run = runner or run_partner_scenario
    scenarios: List[Dict[str, Any]] = []

    def _run(flow: str, sid: str, attempt: int) -> Dict[str, Any]:
        scenario = load_scenario(sid)
        fixture = Path(scenario["_dir"]) / str(scenario.get("workspace") or "workspace")
        ws = run_root / flow / sid / f"attempt_{attempt}" / "workspace"
        if fixture.is_dir():
            shutil.copytree(fixture, ws)
        else:
            # Clean clones (GitHub CI) may lack the gitignored fixture tree;
            # the scenario still runs against an empty workspace.
            ws.mkdir(parents=True, exist_ok=True)
        if config_source_path and (config_source_path / "config").is_dir():
            shutil.copytree(config_source_path / "config", ws / "config", dirs_exist_ok=True)
        env = {"PARTNER_CANARY_FORCE_FLOW": flow,
               "PARTNER_CANARY_DISABLE_FLOW_SWITCH": "1"}
        if flow == "quick_action":
            env["PARTNER_CANARY_FORCE_PROFILE"] = "quick"
        elif flow == "project_iteration":
            env["PARTNER_CANARY_FORCE_PROFILE"] = "deep"
        return run(root, scenario, workspace=ws, extra_env=env,
                   expected_flow=flow, timeout_seconds=timeout_seconds)

    for sid in selected:
        runs_a = [_run(flow_a, sid, i) for i in range(max(1, int(attempts)))]
        runs_b = [_run(flow_b, sid, i) for i in range(max(1, int(attempts)))]
        # A single failed A/B run is usually infra/model variance; retry before
        # using it as evidence for retirement.
        for retry in range(2):
            if any(row.get("ok") for row in runs_a):
                break
            runs_a.append(_run(flow_a, sid, len(runs_a)))
        for retry in range(2):
            if any(row.get("ok") for row in runs_b):
                break
            runs_b.append(_run(flow_b, sid, len(runs_b)))
        best_a = min(runs_a, key=lambda row: (not row.get("ok"), float(row.get("seconds") or 0)))
        best_b = min(runs_b, key=lambda row: (not row.get("ok"), float(row.get("seconds") or 0)))
        a_quality = float((best_a.get("quality") or {}).get("score") or 1.0)
        b_quality = float((best_b.get("quality") or {}).get("score") or 1.0)
        scenarios.append({
            "scenario": sid, "flow_a": best_a, "flow_b": best_b,
            "a_ok": bool(best_a.get("ok")), "b_ok": bool(best_b.get("ok")),
            "a_quality": a_quality, "b_quality": b_quality,
            "quality_regressed": b_quality < a_quality,
            "a_seconds": float(best_a.get("seconds") or 0.0),
            "b_seconds": float(best_b.get("seconds") or 0.0),
            "a_attempts": runs_a,
            "b_attempts": runs_b,
        })
    a_ok = all(row["a_ok"] for row in scenarios)
    b_ok = all(row["b_ok"] for row in scenarios)
    quality_regressed = any(row["quality_regressed"] for row in scenarios)
    a_seconds = sum(row["a_seconds"] for row in scenarios)
    b_seconds = sum(row["b_seconds"] for row in scenarios)
    if b_ok and not quality_regressed and (not a_ok or b_seconds <= a_seconds):
        retire_a = True
        reason = ("flow_a failed at least one scenario; flow_b passes all with no quality "
                  "regression and is no slower, flow_a may be retired"
                  if not a_ok else
                  "flow_b passes all scenarios with no quality regression and is no slower; "
                  "flow_a may be retired")
    elif not b_ok:
        retire_a = False
        reason = "flow_b failed at least one scenario; keep flow_a"
    elif quality_regressed:
        retire_a = False
        reason = "flow_b quality regressed; keep flow_a"
    else:
        retire_a = False
        reason = "both pass; flow_a is faster, keep flow_a"
    recommendation = "retire_flow_a" if retire_a else "retain_flow_a"
    receipt = {
        "ok": a_ok or b_ok,
        "scenario": selected[0] if len(selected) == 1 else "",
        "scenario_ids": selected,
        "scenarios": [{key: row.get(key) for key in (
            "scenario", "a_ok", "b_ok", "a_quality", "b_quality", "quality_regressed",
            "a_seconds", "b_seconds")} for row in scenarios],
        "flow_a": {"name": flow_a, "best": scenarios[0]["flow_a"]},
        "flow_b": {"name": flow_b, "best": scenarios[0]["flow_b"]},
        "a_ok": a_ok, "b_ok": b_ok,
        "quality_regressed": quality_regressed,
        "a_seconds": round(a_seconds, 2), "b_seconds": round(b_seconds, 2),
        "speedup_b_vs_a": (round((a_seconds - b_seconds) / a_seconds, 4) if a_seconds else 0.0),
        "recommendation": recommendation,
        "reason": reason,
        "evidence_refs": [str(run_root / "ab_canary.json")],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if len(selected) == 1:
        receipt["scenario"] = selected[0]
    (run_root / "ab_canary.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    return receipt


def evaluate_flow_candidate(repo_root: str | Path, document: Dict[str, Any], *,
                            scenario_id: str = "research_brief_papers",
                            scenario_ids: Optional[List[str]] = None,
                            workspace_root: str | Path,
                            config_source: str | Path | None = None,
                            timeout_seconds: float = 600.0,
                            attempts: int = 1,
                            runner=None,
                            baseline_receipt: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Run baseline + candidate canary for one or more scenarios, compare, receipt."""

    root = Path(repo_root).expanduser().resolve()
    run_root = Path(workspace_root).expanduser() / CANARY_STATE_REL / str(
        __import__("uuid").uuid4().hex[:12])
    run_root.mkdir(parents=True, exist_ok=True)
    selected = list(scenario_ids or [scenario_id])
    run = runner or run_partner_scenario
    candidate_defs = install_candidate_flow(root, document, run_root / "candidate_defs")
    if not candidate_defs.get("ok"):
        receipt = {"ok": False, "decision": "rejected",
                   "validation": candidate_defs.get("validation") or {},
                   "reason": "candidate flow failed validation"}
        (run_root / "canary.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        return receipt
    config_source_path = Path(config_source).expanduser() if config_source else None
    results: List[Dict[str, Any]] = []
    for sid in selected:
        scenario = load_scenario(sid)
        fixture = Path(scenario["_dir"]) / str(scenario.get("workspace") or "workspace")

        def _prepare(name: str) -> Path:
            ws = run_root / sid / name / "workspace"
            if fixture.is_dir():
                shutil.copytree(fixture, ws)
            else:
                ws.mkdir(parents=True, exist_ok=True)
            if config_source_path and (config_source_path / "config").is_dir():
                shutil.copytree(config_source_path / "config", ws / "config", dirs_exist_ok=True)
            return ws

        baseline_runs: List[Dict[str, Any]] = []
        candidate_runs: List[Dict[str, Any]] = []
        reused_rows = {}
        if isinstance(baseline_receipt, dict):
            for row in baseline_receipt.get("scenarios") or []:
                if isinstance(row, dict) and str(row.get("scenario")) == sid:
                    reused_rows["baseline"] = row.get("baseline")
                    reused_rows["baseline_attempts"] = row.get("baseline_attempts") or []
        if isinstance(reused_rows.get("baseline"), dict) and reused_rows["baseline"].get("ok"):
            baseline = dict(reused_rows["baseline"])
            baseline_runs = list(reused_rows.get("baseline_attempts") or [])
        else:
            # A single failed baseline is usually model variance; retry before
            # declaring a candidate inconclusive (quality gate stays strict).
            max_baseline = max(1, int(attempts)) + 2
            for attempt in range(max_baseline):
                baseline_runs.append(run(root, scenario,
                                         workspace=_prepare(f"baseline_{attempt}"),
                                         flows_dir=None, timeout_seconds=timeout_seconds))
                if baseline_runs[-1].get("ok"):
                    break
            baseline = min(baseline_runs, key=lambda row: (not row.get("ok"), float(row.get("seconds") or 0)))
        for attempt in range(max(1, int(attempts))):
            candidate_runs.append(run(root, scenario,
                                      workspace=_prepare(f"candidate_{attempt}"),
                                      flows_dir=candidate_defs["definitions_dir"],
                                      timeout_seconds=timeout_seconds))
        candidate = min(candidate_runs, key=lambda row: (not row.get("ok"), float(row.get("seconds") or 0)))
        baseline_quality = float((baseline.get("quality") or {}).get("score") or 1.0)
        candidate_quality = float((candidate.get("quality") or {}).get("score") or 1.0)
        baseline_ok_rate = (sum(1 for row in baseline_runs if row.get("ok"))
                            / len(baseline_runs)) if baseline_runs else (1.0 if baseline.get("ok") else 0.0)
        candidate_ok_rate = (sum(1 for row in candidate_runs if row.get("ok"))
                             / len(candidate_runs)) if candidate_runs else (1.0 if candidate.get("ok") else 0.0)
        baseline_median = _median([float(row.get("seconds") or 0) for row in baseline_runs]) if baseline_runs else float(baseline.get("seconds") or 0)
        candidate_median = _median([float(row.get("seconds") or 0) for row in candidate_runs]) if candidate_runs else float(candidate.get("seconds") or 0)
        results.append({"scenario": sid, "baseline": baseline,
                        "candidate_run": candidate,
                        "baseline_quality": baseline_quality,
                        "candidate_quality": candidate_quality,
                        "quality_regressed": candidate_quality < baseline_quality,
                        "baseline_ok_rate": round(baseline_ok_rate, 4),
                        "candidate_ok_rate": round(candidate_ok_rate, 4),
                        "baseline_median_seconds": round(baseline_median, 2),
                        "candidate_median_seconds": round(candidate_median, 2),
                        "baseline_attempts": baseline_runs,
                        "candidate_attempts": candidate_runs})
    baseline_ok = all(row["baseline"].get("ok") for row in results)
    candidate_ok = all(row["candidate_run"].get("ok") for row in results)
    baseline_seconds = sum(float(row["baseline"].get("seconds") or 0.0) for row in results)
    candidate_seconds = sum(float(row["candidate_run"].get("seconds") or 0.0) for row in results)
    speedup = (round((baseline_seconds - candidate_seconds) / baseline_seconds, 4)
               if baseline_seconds > 0 else 0.0)
    quality_regressed = any(row["quality_regressed"] for row in results)
    stable_candidate = all(row["candidate_ok_rate"] >= 1.0 for row in results)
    stable_speed = (all(row["candidate_median_seconds"] <= row["baseline_median_seconds"]
                        for row in results)
                    if int(attempts) >= 2 else candidate_seconds <= baseline_seconds)
    improved = (candidate_ok and baseline_ok and not quality_regressed
                and stable_candidate and stable_speed)
    decision = ("rejected" if (not candidate_ok or quality_regressed)
                else "promoted" if improved else "inconclusive")
    receipt = {
        "ok": candidate_ok,
        "decision": decision,
        "scenarios": results,
        "scenario_ids": selected,
        "candidate": candidate_defs["validation"],
        "baseline_seconds": round(baseline_seconds, 2),
        "candidate_seconds": round(candidate_seconds, 2),
        "speedup_ratio": speedup,
        "baseline_ok": baseline_ok,
        "candidate_ok": candidate_ok,
        "quality_regressed": quality_regressed,
        "stability": {
            "baseline_seconds_median": round(_median(
                [row["baseline_median_seconds"] for row in results]), 2),
            "candidate_seconds_median": round(_median(
                [row["candidate_median_seconds"] for row in results]), 2),
            "baseline_ok_rate": round(
                sum(row["baseline_ok_rate"] for row in results) / len(results), 4) if results else 0.0,
            "candidate_ok_rate": round(
                sum(row["candidate_ok_rate"] for row in results) / len(results), 4) if results else 0.0,
            "attempts": max(1, int(attempts)),
            "stable_gate": "median+ok_rate" if int(attempts) >= 2 else "best_of",
            "stable_candidate": stable_candidate,
            "stable_speed": stable_speed,
        },
        "candidate_quality_mean": round(
            sum(row["candidate_quality"] for row in results) / len(results), 4) if results else 0.0,
        "evidence_refs": [str(run_root / "canary.json"), str(candidate_defs["definitions_dir"])],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if len(results) == 1:
        # Backwards-compatible top-level fields for a single scenario.
        receipt["baseline"] = results[0]["baseline"]
        receipt["candidate_run"] = results[0]["candidate_run"]
        receipt["scenario"] = results[0]["scenario"]
    (run_root / "canary.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    return receipt


__all__ = ["CANARY_STATE_REL", "SCENARIOS_DIR", "evaluate_flow_ab",
           "evaluate_flow_candidate",
           "install_candidate_flow", "list_scenarios", "load_scenario",
           "run_partner_scenario", "scenario_for_flow", "scenarios_for_flow"]
