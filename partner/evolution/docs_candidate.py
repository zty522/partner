"""Docs candidate validation: user-need driven documentation updates.

Public docs (`docs/rsi/**`) and local docs (`docs-local/**`) are different
products: public docs must build, link, avoid secrets/private paths and stay
within size limits; local docs may contain workspace-local status but still must
not carry credentials.  A docs-only candidate is validated in an isolated git
worktree before it can be applied.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from partner.evolution.flow_code import _cleanup_worktree, _prepare_worktree, code_patch_paths

PUBLIC_PREFIX = "docs/rsi/"
LOCAL_PREFIX = "docs-local/"
DENY_PATTERNS = (
    re.compile(r"/(?:home|root|export|private)/"),
    re.compile(r"[A-Za-z]:\\\\"),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\.partner_private_patterns"),
)


def _added_lines(unified_diff: str) -> List[str]:
    return [line[1:] for line in str(unified_diff or "").splitlines()
            if line.startswith("+") and not line.startswith("+++")]


def apply_policy(target: str) -> str:
    """Application policy is orthogonal to candidate mechanics.

    A docs candidate always gets the same diff/privacy/build validation; the
    target's visibility decides whether it may be auto-applied (local) or must be
    approved (public).  This keeps the subclass relationship from implying the
    same permissions.
    """

    value = str(target or "")
    if value.startswith(LOCAL_PREFIX):
        return "auto"
    if value.startswith(PUBLIC_PREFIX):
        return "approval"
    return "reject"


def validate_docs_patch(repo_root: str | Path, unified_diff: str, *,
                        target_files: Optional[List[str]] = None,
                        run_checks: bool = True) -> Dict[str, Any]:
    """Validate a docs patch; optionally apply it in a worktree and run docs CI."""

    root = Path(repo_root).expanduser().resolve()
    paths = [str(value) for value in (target_files or code_patch_paths(unified_diff))]
    problems: List[str] = []
    if not paths:
        problems.append("docs patch touches no target files")
    for path in paths:
        if not (path.startswith(PUBLIC_PREFIX) or path.startswith(LOCAL_PREFIX)):
            problems.append(f"docs patch must target {PUBLIC_PREFIX} or {LOCAL_PREFIX}: {path}")
    added = "\n".join(_added_lines(unified_diff))
    for pattern in DENY_PATTERNS:
        if pattern.search(added):
            problems.append(f"docs patch contains forbidden pattern: {pattern.pattern}")
    checks: Dict[str, Any] = {}
    if not problems and run_checks:
        prepared = _prepare_worktree(root, unified_diff,
                                     Path(tempfile.mkdtemp(prefix="docs_cand_")))
        if not prepared.get("ok"):
            problems.append(prepared.get("error") or "docs worktree apply failed")
        else:
            try:
                for command in (["tools/build_docs_catalog.py"], ["scripts/check_docs.py"]):
                    result = subprocess.run([sys.executable, *command],
                                            cwd=prepared["repo"], capture_output=True,
                                            text=True, timeout=180)
                    checks[command[0]] = {"returncode": result.returncode,
                                          "output": (result.stdout + result.stderr)[-2000:]}
                    if result.returncode != 0:
                        problems.append(f"{command[0]} failed: {result.stderr[-500:]}")
                        break
            finally:
                _cleanup_worktree(root, prepared["repo"])
    return {"ok": not problems, "paths": paths, "problems": problems, "checks": checks}


def docs_freshness_gate(changed_paths: List[str], docs_paths: List[str]) -> Dict[str, Any]:
    """A behaviour change should come with docs; returns advisory missing docs."""

    behaviour = [path for path in changed_paths
                 if path.startswith("partner/events/")
                 or path.startswith("partner/application/")
                 or path.startswith("partner/event_flows/definitions/")
                 or path.startswith("partner/web/")]
    documented = [path for path in docs_paths
                  if path.startswith(PUBLIC_PREFIX) or path.startswith(LOCAL_PREFIX)]
    return {"ok": not behaviour or bool(documented),
            "behaviour_paths": behaviour, "docs_paths": documented,
            "reason": ("no docs update for behaviour change" if behaviour and not documented
                       else "docs freshness satisfied")}


__all__ = ["DENY_PATTERNS", "LOCAL_PREFIX", "PUBLIC_PREFIX", "apply_policy",
           "docs_freshness_gate", "validate_docs_patch"]
