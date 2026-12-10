"""Apply a promoted candidate to production code and collect a real outcome.

The self-evolution lab used to stop at ``decision=promoted`` with
``production_effective=False``: the patch was never applied and the outcome was
an operator claim.  This module closes that loop *only when the caller explicitly
asks for it* (``intent_contract.production_apply`` / lab ``--apply-production``):

1. verify the candidate is a code patch and the repository is clean for its
   target files;
2. ``git apply --check`` then apply and commit the patch to the production repo;
3. collect outcome evidence automatically: the candidate's reproducer and
   regression tests run in the production repo after the patch;
4. on test failure the commit is reverted (rollback) -- production must never
   stay on a failing candidate.

The user-facing business turn is recorded as ``deferred`` with an explicit next
action, because restarting the executor from inside a running executor Job would
kill the very Job collecting the outcome.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List

APPLIED_REL = Path("state") / "evolution" / "applied"
MAX_TEST_SECONDS = int(os.environ.get("PARTNER_APPLY_TEST_TIMEOUT", "600"))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _git(args: Iterable[str], cwd: Path, timeout: int = 120) -> tuple[int, str, str]:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, timeout=timeout)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def repo_root_from_workspace(workspace: str) -> Path:
    """The production code repository (not the runtime workspace)."""

    override = str(os.environ.get("PARTNER_REPO_ROOT") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    import partner

    return Path(partner.__file__).resolve().parents[1]


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _clean_targets(repo_root: Path, target_files: List[str]) -> tuple[bool, str]:
    if not target_files:
        return True, ""
    code, out, err = _git(["status", "--porcelain", "--", *target_files], repo_root)
    if code != 0:
        return False, err.strip() or "git status failed"
    dirty = [line for line in out.splitlines() if line.strip()]
    if dirty:
        return False, "target files dirty before apply: " + "; ".join(dirty[:5])
    return True, ""


def _run_pytest(repo_root: Path, node_ids: List[str], timeout: int = MAX_TEST_SECONDS) -> Dict[str, Any]:
    if not node_ids:
        return {"ok": True, "skipped": True, "reason": "no tests declared", "node_ids": []}
    started = time.time()
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", *node_ids],
                          cwd=str(repo_root), capture_output=True, text=True,
                          timeout=timeout)
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "node_ids": list(node_ids),
        "seconds": round(time.time() - started, 2),
        "tail": (proc.stdout or "")[-4000:],
        "stderr_tail": (proc.stderr or "")[-1500:],
    }


def _run_benchmark(repo_root: Path, workspace: str, candidate_id: str,
                   phase: str) -> Dict[str, Any]:
    """Run the deterministic benchmark fast suite in the production repo.

    The benchmark task set is the RSI gate: a candidate that breaks it must never
    stay applied.  Preflight runs before the patch, candidate runs after it.
    """

    out_dir = (Path(workspace).expanduser() / APPLIED_REL / candidate_id
               / "benchmark" / phase)
    command = [sys.executable, str(repo_root / "benchmark" / "runners" / "run_suite.py"),
               "--fast", "--out", str(out_dir)]
    started = time.time()
    try:
        proc = subprocess.run(command, cwd=str(repo_root), capture_output=True,
                              text=True, timeout=300)
        report_path = out_dir / "report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        from benchmark.rsi import gates

        ok, reason = gates.fast_suite_passed(report) if report else (False, "no benchmark report")
        summary = report.get("summary") or {}
        return {
            "ok": bool(ok and proc.returncode == 0),
            "reason": "" if ok and proc.returncode == 0 else (reason or (proc.stderr or "")[-300:]),
            "phase": phase,
            "exit_code": proc.returncode,
            "seconds": round(time.time() - started, 2),
            "summary": summary,
            "task_ids": [str(row.get("task_id")) for row in report.get("tasks") or []],
            "report": str(report_path),
            "tail": ((proc.stdout or "") + (proc.stderr or ""))[-2000:],
        }
    except Exception as exc:  # noqa: BLE001 - a benchmark failure is a gate failure
        return {"ok": False, "phase": phase,
                "reason": f"{type(exc).__name__}: {exc}"[:400],
                "seconds": round(time.time() - started, 2),
                "summary": {}, "task_ids": [], "report": ""}


def apply_promoted_candidate(
    workspace: str,
    candidate: Dict[str, Any],
    *,
    repo_root: str | os.PathLike[str] | None = None,
    test_timeout: int = MAX_TEST_SECONDS,
    benchmark_gate: bool = True,
    benchmark_runner: Callable[..., Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Apply + verify + commit (or revert) one promoted code-patch candidate."""

    root = Path(repo_root).expanduser().resolve() if repo_root else repo_root_from_workspace(workspace)
    candidate_id = str(candidate.get("candidate_id") or "")
    patch = str(candidate.get("unified_diff") or "")
    target_files = [str(value) for value in candidate.get("target_files") or [] if str(value)]
    receipt_dir = Path(workspace).expanduser() / APPLIED_REL / candidate_id
    receipt: Dict[str, Any] = {
        "_workspace": str(Path(workspace).expanduser()),
        "candidate_id": candidate_id,
        "repo_root": str(root),
        "started_at": _now(),
        "applied": False,
        "rolled_back": False,
        "production_effective": False,
        "tests": {},
        "benchmark": {},
        "business": {
            "status": "deferred",
            "reason": "outcome collector runs the benchmark task set after the Job is terminal",
        },
    }
    if not candidate_id:
        receipt["reason"] = "candidate_id is required"
        _write_json(receipt_dir / "apply.json", receipt)
        return receipt
    if not patch.strip():
        receipt["reason"] = "candidate has no unified_diff (workflow/docs candidates are not auto-applied)"
        _write_json(receipt_dir / "apply.json", receipt)
        return receipt
    clean, reason = _clean_targets(root, target_files)
    if not clean:
        receipt["reason"] = reason
        _write_json(receipt_dir / "apply.json", receipt)
        return receipt
    runner = benchmark_runner or _run_benchmark
    if benchmark_gate:
        preflight = runner(root, workspace, candidate_id, "preflight")
        receipt["benchmark"] = {"preflight": preflight}
        if not preflight.get("ok"):
            receipt["reason"] = ("benchmark preflight failed: "
                                + str(preflight.get("reason") or "")[:300])
            return _finish(receipt, receipt_dir)
    code, _, err = _git(["rev-parse", "HEAD"], root)
    pre_commit = (code == 0 and _.strip()) or ""
    sidecar = root / ".partner_apply_candidate.patch"
    try:
        sidecar.write_text(patch, encoding="utf-8")
        code, _, err = _git(["apply", "--check", str(sidecar)], root)
        if code != 0:
            receipt["reason"] = f"git apply --check failed: {err.strip()[:400]}"
            return _finish(receipt, receipt_dir)
        code, _, err = _git(["apply", str(sidecar)], root)
        if code != 0:
            receipt["reason"] = f"git apply failed: {err.strip()[:400]}"
            return _finish(receipt, receipt_dir)
        if target_files:
            code, _, err = _git(["add", "--", *target_files], root)
            if code != 0:
                receipt["reason"] = f"git add failed: {err.strip()[:400]}"
                return _finish(receipt, receipt_dir)
        message = f"evolution(production-apply): {candidate_id} -> {', '.join(target_files[:3])}"
        code, _, err = _git(["commit", "--no-verify", "-m", message], root)
        if code != 0:
            receipt["reason"] = f"git commit failed: {err.strip()[:400]}"
            return _finish(receipt, receipt_dir)
        code, out, _ = _git(["rev-parse", "HEAD"], root)
        applied_commit = out.strip() if code == 0 else ""
        receipt.update({"applied": True, "production_effective": True,
                        "pre_commit": pre_commit, "applied_commit": applied_commit,
                        "target_files": target_files})
        tests = _run_pytest(root, [str(v) for v in candidate.get("reproducer_tests") or []] +
                            [str(v) for v in candidate.get("regression_tests") or []],
                            timeout=test_timeout)
        receipt["tests"] = tests
        candidate_bench = runner(root, workspace, candidate_id, "candidate") if benchmark_gate else {"ok": True, "skipped": True}
        receipt["benchmark"]["candidate"] = candidate_bench
        if not tests["ok"]:
            code, _, err = _git(["revert", "--no-edit", applied_commit], root)
            receipt.update({"rolled_back": code == 0,
                            "production_effective": False,
                            "reason": "post-apply tests failed; candidate reverted"})
        elif not candidate_bench.get("ok"):
            code, _, err = _git(["revert", "--no-edit", applied_commit], root)
            receipt.update({"rolled_back": code == 0,
                            "production_effective": False,
                            "reason": "benchmark gate failed; candidate reverted"})
        else:
            receipt["reason"] = "production tests + benchmark gate pass; candidate stays applied"
    except Exception as exc:  # noqa: BLE001 - never leave a half-applied tree
        receipt["reason"] = f"{type(exc).__name__}: {exc}"
        try:
            _git(["reset", "--hard", pre_commit or "HEAD"], root)
            receipt["rolled_back"] = True
            receipt["production_effective"] = False
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            sidecar.unlink(missing_ok=True)
        except OSError:
            pass
    return _finish(receipt, receipt_dir)


def _finish(receipt: Dict[str, Any], receipt_dir: Path) -> Dict[str, Any]:
    # The apply/outcome_recorded Event is appended by the caller (self-evolution
    # Event layer), keeping capability (evolution) free of product (governance)
    # imports so the package graph stays acyclic.
    receipt["finished_at"] = _now()
    _write_json(receipt_dir / "apply.json", receipt)
    return receipt


__all__ = ["APPLIED_REL", "_run_benchmark", "apply_promoted_candidate",
           "repo_root_from_workspace"]
