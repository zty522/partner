"""Compatibility wrapper: flow candidate operations live in the flows layer.

``partner/event_flows/governed.py`` owns validation/staging; product/evolution
code reaches it through kernel ports so the architecture layers stay acyclic.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from partner.kernel.ports import (flow_candidate_files as _files,
                                  flow_candidate_stage as _stage,
                                  flow_candidate_validate as _validate)

DEFINITIONS_REL = Path("partner") / "event_flows" / "definitions"
INDEX_FILE = "index.json"


class FlowCandidateError(ValueError):
    pass


def validate_flow_candidate(repo_root: str | Path | None, document: Any) -> Dict[str, Any]:
    return _validate(document, repo_root=repo_root)


def stage_flow_candidate(repo_root: str | Path | None, document: Dict[str, Any], *,
                         stage_dir: str | Path) -> Dict[str, Any]:
    return _stage(document, repo_root=repo_root, stage_dir=stage_dir)


def flow_candidate_files(repo_root: str | Path | None, document: Dict[str, Any]) -> Dict[str, str]:
    try:
        return _files(document, repo_root=repo_root)
    except ValueError as exc:
        raise FlowCandidateError(str(exc)) from exc


__all__ = ["DEFINITIONS_REL", "FlowCandidateError", "flow_candidate_files",
           "stage_flow_candidate", "validate_flow_candidate"]
