"""Feature composite candidates: multi-artifact changes from a user need.

A feature is not a single patch: it may need a handler code change, docs, a flow
definition, tests and a UI/config change.  This module validates the contract,
applies all artifacts together in an isolated tree (archive fallback on old git),
runs declared tests/docs checks, and records a receipt.  Nothing is applied to the
production repo by this module; risk is high and approval is required.
"""
from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.evolution.docs_candidate import validate_docs_patch
from partner.evolution.flow_code import (_cleanup_worktree, _prepare_worktree,
                                         code_patch_paths)

FEATURE_STATE_REL = Path("state") / "evolution" / "features"
ALLOWED_ARTIFACTS = {"code_patch", "docs_patch", "flow", "tests", "ui", "config", "skill", "prompt"}
REQUIRED_ARTIFACTS = {"code_patch", "docs_patch"}


def _frozen_patterns(repo_root: Path) -> List[str]:
    try:
        import yaml

        data = yaml.safe_load((repo_root / "partner/governance/freeze_boundary.yaml").read_text(
            encoding="utf-8"))
        return [str(value) for value in (data or {}).get("frozen_layers") or []]
    except Exception:  # noqa: BLE001
        return []


def validate_feature_candidate(repo_root: str | Path, candidate: Dict[str, Any]) -> Dict[str, Any]:
    root = Path(repo_root).expanduser().resolve()
    problems: List[str] = []
    if not isinstance(candidate, dict) or not candidate.get("title"):
        problems.append("feature needs a title")
    artifacts = candidate.get("artifacts") if isinstance(candidate.get("artifacts"), list) else []
    kinds = [str(item.get("artifact_type") or "") for item in artifacts if isinstance(item, dict)]
    missing = REQUIRED_ARTIFACTS - set(kinds)
    if missing:
        problems.append("feature misses required artifacts: " + ", ".join(sorted(missing)))
    for kind in kinds:
        if kind not in ALLOWED_ARTIFACTS:
            problems.append(f"unsupported feature artifact: {kind}")
    frozen = _frozen_patterns(root)
    code_paths: List[str] = []
    docs_paths: List[str] = []
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        kind = str(artifact.get("artifact_type") or "")
        if kind in {"code_patch", "ui", "config"}:
            paths = [str(value) for value in (artifact.get("target_files") or
                                              code_patch_paths(str(artifact.get("unified_diff") or "")))]
            if not paths:
                problems.append(f"{kind}: no target files")
            for path in paths:
                code_paths.append(path)
                if not path.startswith("partner/"):
                    problems.append(f"{kind} outside partner/: {path}")
                if any(path.startswith(prefix) for prefix in
                       ("docs/", "tests/", "benchmark/", "docs-local/")):
                    problems.append(f"{kind} must not touch {path}")
                if any(fnmatch.fnmatch(path, pattern) for pattern in frozen):
                    problems.append(f"{kind} touches frozen path {path}")
        elif kind == "docs_patch":
            target = [str(value) for value in (artifact.get("target_files") or
                                               code_patch_paths(str(artifact.get("unified_diff") or "")))]
            docs_paths.extend(target)
            validation = validate_docs_patch(root, str(artifact.get("unified_diff") or ""),
                                              target_files=target, run_checks=False)
            if not validation.get("ok"):
                problems.extend(validation.get("problems") or [])
        elif kind == "flow":
            from partner.evolution.flow_candidate import validate_flow_candidate

            flow_document = artifact.get("flow_document") or {}
            flow_validation = validate_flow_candidate(root, flow_document)
            if not flow_validation.get("ok"):
                problems.append("flow invalid: " + "; ".join(flow_validation.get("problems") or [])[:400])
    if kinds and not code_paths:
        problems.append("feature misses code/UI/config changes")
    if kinds and not docs_paths:
        problems.append("feature misses docs changes")
    return {
        "ok": not problems,
        "problems": problems,
        "artifact_types": kinds,
        "code_paths": code_paths,
        "docs_paths": docs_paths,
        "risk_level": "high",
        "requires_approval": True,
        "rollback": "revert the feature commit; restore previous flow definitions/docs",
    }


def stage_feature_candidate(workspace: str | Path, repo_root: str | Path,
                            candidate: Dict[str, Any], *,
                            run_checks: bool = True,
                            test_paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """Apply all feature artifacts in an isolated tree and run checks."""

    root = Path(repo_root).expanduser().resolve()
    feature_id = str(candidate.get("feature_id") or f"feature_{uuid.uuid4().hex[:12]}")
    out = Path(workspace).expanduser() / FEATURE_STATE_REL / feature_id
    out.mkdir(parents=True, exist_ok=True)
    validation = validate_feature_candidate(root, candidate)
    receipt: Dict[str, Any] = {"feature_id": feature_id, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "validation": validation, "checks": {}, "ok": False}
    if not validation.get("ok"):
        receipt["reason"] = "feature validation failed"
        (out / "feature.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
        return receipt
    artifacts = [item for item in candidate["artifacts"] if isinstance(item, dict)]
    combined = "\n".join(str(item.get("unified_diff") or "") for item in artifacts
                         if str(item.get("unified_diff") or "").strip())
    prepared = _prepare_worktree(root, combined, Path(tempfile.mkdtemp(prefix="feature_")))
    receipt["isolation"] = prepared
    if not prepared.get("ok"):
        receipt["reason"] = prepared.get("error") or "isolated apply failed"
        (out / "feature.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
        return receipt
    isolated = Path(prepared["repo"])
    try:
        # Flow artifact: write definitions/index preview from the candidate.
        for artifact in artifacts:
            if str(artifact.get("artifact_type")) == "flow":
                document = artifact.get("flow_document") or {}
                name = str(document.get("name") or "candidate_flow")
                version = str(document.get("version") or "0.0.0")
                defs = isolated / "partner/event_flows/definitions"
                defs.mkdir(parents=True, exist_ok=True)
                (defs / f"{name}__{version}.json").write_text(
                    json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                index_path = defs / "index.json"
                try:
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    index = {"active": {}, "files": []}
                index.setdefault("active", {})[name] = version
                files = list(index.get("files") or [])
                if f"{name}__{version}.json" not in files:
                    files.append(f"{name}__{version}.json")
                index["files"] = files
                index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
        if run_checks:
            for command in (["tools/build_docs_catalog.py"], ["scripts/check_docs.py"]):
                done = subprocess.run([sys.executable, *command], cwd=str(isolated),
                                      capture_output=True, text=True, timeout=240)
                receipt["checks"][command[0]] = {"returncode": done.returncode,
                                                 "output": (done.stdout + done.stderr)[-1500:]}
                if done.returncode != 0:
                    receipt["reason"] = f"feature check failed: {command[0]}"
                    return receipt
            paths = list(test_paths or [])
            if paths:
                done = subprocess.run([sys.executable, "-m", "pytest", "-q", *paths],
                                      cwd=str(isolated), capture_output=True, text=True,
                                      timeout=300)
                receipt["checks"]["pytest"] = {"returncode": done.returncode,
                                               "output": (done.stdout + done.stderr)[-2000:]}
                if done.returncode != 0:
                    receipt["reason"] = "feature tests failed"
                    return receipt
        receipt["ok"] = True
        receipt["reason"] = "feature staged in isolated tree"
        return receipt
    finally:
        _cleanup_worktree(root, str(isolated))
        (out / "feature.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")


__all__ = ["ALLOWED_ARTIFACTS", "FEATURE_STATE_REL", "REQUIRED_ARTIFACTS",
           "stage_feature_candidate", "validate_feature_candidate"]
