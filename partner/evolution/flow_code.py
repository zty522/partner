"""Composite flow + handler code candidates.

A flow node can only use an existing event type unless the handler code changes
together with it.  This module coordinates the two capabilities:

* preflight validation (flow schema + code-patch paths + freeze boundary + the
  patch references the flow's event types);
* an isolated git-worktree canary where the code patch and the flow candidate are
  applied together, so a flow cannot be promoted on an implementation that does
  not exist in the same candidate.
"""
from __future__ import annotations

import fnmatch
import json
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.evolution.flow_canary import evaluate_flow_candidate

COMPOSITE_STATE_REL = Path("state") / "evolution" / "composite"
DENY_PREFIXES = ("docs/", "tests/", "benchmark/", "AGENTS.md", "CLAUDE.md")


def _frozen_patterns(repo_root: Path) -> List[str]:
    try:
        import yaml

        data = yaml.safe_load((repo_root / "partner/governance/freeze_boundary.yaml").read_text(
            encoding="utf-8"))
        return [str(value) for value in (data or {}).get("frozen_layers") or []]
    except Exception:  # noqa: BLE001 - missing rules means no frozen check
        return []


def code_patch_paths(unified_diff: str) -> List[str]:
    paths: List[str] = []
    for line in str(unified_diff or "").splitlines():
        if line.startswith("+++ b/") or line.startswith("--- a/"):
            path = line[6:].strip()
            if path and path not in paths:
                paths.append(path)
    return paths


def flow_event_types(document: Dict[str, Any]) -> List[str]:
    return sorted({str(node.get("event_type") or "") for node in document.get("nodes") or []
                   if str(node.get("event_type") or "")})


def validate_flow_code_candidate(repo_root: str | Path, flow_document: Dict[str, Any],
                                 unified_diff: str, *,
                                 target_files: Optional[List[str]] = None) -> Dict[str, Any]:
    from partner.evolution.flow_candidate import validate_flow_candidate

    root = Path(repo_root).expanduser().resolve()
    problems: List[str] = []
    flow_validation = validate_flow_candidate(root, flow_document)
    if not flow_validation.get("ok"):
        problems.append("flow invalid: " + "; ".join(flow_validation.get("problems") or [])[:400])
    paths = [str(value) for value in (target_files or code_patch_paths(unified_diff))]
    if not paths:
        problems.append("code patch touches no target files")
    frozen = _frozen_patterns(root)
    for path in paths:
        if any(path.startswith(prefix) for prefix in DENY_PREFIXES):
            problems.append(f"code patch must not touch {path}")
        if any(fnmatch.fnmatch(path, pattern) for pattern in frozen):
            problems.append(f"code patch touches frozen path {path}")
        if not path.startswith("partner/"):
            problems.append(f"code patch outside partner/: {path}")
    event_types = flow_event_types(flow_document)
    diff_text = str(unified_diff or "")
    referenced = [event for event in event_types
                  if event in diff_text or event.split(".")[-1] in diff_text]
    if event_types and not referenced:
        problems.append("code patch does not reference any event type used by the flow")
    return {
        "ok": not problems,
        "flow_validation": flow_validation,
        "code_paths": paths,
        "event_types": event_types,
        "referenced_event_types": referenced,
        "frozen_patterns": len(frozen),
        "problems": problems,
    }


def _prepare_worktree(repo_root: Path, unified_diff: str, run_root: Path) -> Dict[str, Any]:
    """Create an isolated source tree and apply the code patch.

    Prefer ``git worktree``; on old git builds (this host has 1.8, which has no
    worktree command) fall back to ``git archive HEAD | tar -x`` + GNU patch.
    """

    repo = run_root / "repo"
    repo.parent.mkdir(parents=True, exist_ok=True)
    added = False
    try:
        subprocess.run(["git", "-C", str(repo_root), "worktree", "add", "--detach",
                        str(repo), "HEAD"],
                       check=True, capture_output=True, text=True, timeout=180)
        added = True
        applied = subprocess.run(["git", "-C", str(repo), "apply", "-"],
                                 input=unified_diff, capture_output=True, text=True,
                                 timeout=120)
        if applied.returncode != 0:
            return {"ok": False, "error": "git apply failed: " + applied.stderr[:500],
                    "repo": str(repo), "cleanup": True, "isolation": "worktree"}
        return {"ok": True, "repo": str(repo), "cleanup": True, "isolation": "worktree"}
    except Exception as exc:  # noqa: BLE001
        if added:
            try:
                subprocess.run(["git", "-C", str(repo_root), "worktree", "remove", "--force",
                                str(repo)], capture_output=True, text=True, timeout=60)
            except Exception:  # noqa: BLE001
                pass
        # Fallback for old git: archive HEAD and apply with GNU patch.
        try:
            if repo.exists():
                shutil.rmtree(repo)
            repo.mkdir(parents=True, exist_ok=True)
            archive = subprocess.run(["git", "archive", "HEAD"], cwd=str(repo_root),
                                     capture_output=True, timeout=180)
            if archive.returncode != 0:
                return {"ok": False, "error": "git archive failed: "
                        + archive.stderr.decode("utf-8", "replace")[:400],
                        "repo": str(repo), "cleanup": True, "isolation": "archive"}
            extract = subprocess.run(["tar", "-x", "-C", str(repo)],
                                     input=archive.stdout, capture_output=True, timeout=180)
            if extract.returncode != 0:
                return {"ok": False, "error": "tar extract failed: "
                        + extract.stderr.decode("utf-8", "replace")[:400],
                        "repo": str(repo), "cleanup": True, "isolation": "archive"}
            applied = subprocess.run(["patch", "-p1", "--batch", "--forward"],
                                     cwd=str(repo), input=unified_diff,
                                     capture_output=True, text=True, timeout=120)
            if applied.returncode != 0:
                return {"ok": False, "error": "patch apply failed: "
                        + (applied.stderr or applied.stdout)[:500],
                        "repo": str(repo), "cleanup": True, "isolation": "archive"}
            return {"ok": True, "repo": str(repo), "cleanup": True, "isolation": "archive"}
        except Exception as fallback_exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}/{type(fallback_exc).__name__}: "
                    f"{exc}; {fallback_exc}", "repo": str(repo), "isolation": "archive"}


def _cleanup_worktree(repo_root: Path, repo: str) -> None:
    try:
        subprocess.run(["git", "-C", str(repo_root), "worktree", "remove", "--force", repo],
                       capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        pass
    path = Path(repo)
    if path.exists():
        try:
            shutil.rmtree(path, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass


def evaluate_flow_code_candidate(repo_root: str | Path, flow_document: Dict[str, Any],
                                 unified_diff: str, *,
                                 scenario_ids: List[str],
                                 workspace_root: str | Path,
                                 config_source: str | Path | None = None,
                                 attempts: int = 1,
                                 runner=None) -> Dict[str, Any]:
    """Validate + canary a flow candidate together with its handler code patch."""

    root = Path(repo_root).expanduser().resolve()
    ws = Path(workspace_root).expanduser().resolve()
    composite_id = f"composite_{uuid.uuid4().hex[:12]}"
    out_dir = ws / COMPOSITE_STATE_REL / composite_id
    out_dir.mkdir(parents=True, exist_ok=True)
    validation = validate_flow_code_candidate(root, flow_document, unified_diff)
    receipt: Dict[str, Any] = {"composite_id": composite_id, "validation": validation,
                               "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if not validation.get("ok"):
        receipt.update({"ok": False, "decision": "rejected",
                        "reason": "composite preflight failed: "
                                  + "; ".join(validation["problems"])[:500]})
        (out_dir / "composite.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8")
        return receipt
    prepared = _prepare_worktree(root, unified_diff, out_dir)
    receipt["worktree"] = prepared
    if not prepared.get("ok"):
        receipt.update({"ok": False, "decision": "rejected",
                        "reason": prepared.get("error") or "worktree preparation failed"})
        (out_dir / "composite.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8")
        return receipt
    try:
        canary = evaluate_flow_candidate(
            prepared["repo"], flow_document, scenario_ids=scenario_ids,
            workspace_root=ws, config_source=config_source,
            attempts=max(1, int(attempts)), runner=runner)
        receipt["canary"] = canary
        receipt["ok"] = bool(canary.get("ok"))
        receipt["decision"] = canary.get("decision")
        receipt["reason"] = "composite canary " + str(canary.get("decision") or "")
    finally:
        _cleanup_worktree(root, prepared["repo"])
    (out_dir / "composite.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    return receipt


__all__ = ["COMPOSITE_STATE_REL", "code_patch_paths", "evaluate_flow_code_candidate",
           "flow_event_types", "validate_flow_code_candidate"]
