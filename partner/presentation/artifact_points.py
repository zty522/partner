"""Force the round's real artifact points into the delivered bubble.

Composer/critic prose can stay conservative even when the flow produced concrete
findings (retrieval notes, execute receipts, review points).  This module derives
the points deterministically from the round's artifacts and enforces their
presence in the final message: if a deep round produced N artifact points, the
bubble must quote them (missing ones are appended verbatim, never invented).

Deterministic only: no model call, no new claims -- points come from the
round's own outputs (`message_critic.reviews`, `points`/`key_points` fields, or an
explicit "三条要点：..." list).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List

_HEADER = "要点（来自本轮产物回读）："
_ENUM_RE = re.compile(r"(?:^|[；;。\n])\s*(?:[一二三四五六七八九十]+[、.．]|\d+[)）.])\s*")
_CN_SPLIT_RE = re.compile(r"[；;]\s*(?=[一二三四五六七八九十]+[是、.]|\d+[)）.]|)")
_POINTS_PREFIX_RE = re.compile(r"(?:[三3]条|核心|关键)?要点\s*[：:]\s*")


def _clean_point(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip(" \t-•·。；;，,：:")
    # Drop leaked internal markers such as artifact_count/event_id narration.
    text = re.sub(r"artifact_count[^，。；]*", "", text)
    return text.strip(" ，,；;")[:160]


def _split_points(text: str) -> List[str]:
    body = _POINTS_PREFIX_RE.split(str(text or ""), maxsplit=1)
    if len(body) < 2:
        return []
    points = [item for item in _CN_SPLIT_RE.split(body[1]) if _clean_point(item)]
    cleaned = []
    for point in points:
        point = _clean_point(re.sub(r"^(?:一是|二是|三是|四是|五是)", "", point))
        if point:
            cleaned.append(point)
    return cleaned[:6]


def _points_from_value(value: Any) -> List[str]:
    if isinstance(value, list):
        rows = value
    elif isinstance(value, dict):
        for key in ("points", "key_points", "要点", "findings", "conclusions",
                    "bullets", "highlights"):
            if key in value:
                return _points_from_value(value.get(key))
        return []
    else:
        return _split_points(str(value or ""))
    points = []
    for row in rows:
        if isinstance(row, dict):
            row = row.get("text") or row.get("point") or row.get("summary") or row.get("claim") or ""
        point = _clean_point(row)
        if point:
            points.append(point)
    return points


def _clean_note(value: Any) -> str:
    text = str(value or "")
    text = re.split(r"（依据[:：]", text, maxsplit=1)[0]
    text = re.sub(r"\s+", " ", text).strip(" 　-•·。；;")
    return text[:160]


def _points_from_deep_read(workspace: str, job_id: str) -> List[str]:
    """Read the job-level deep_read.json produced by the deep research flow."""

    if not workspace or not job_id:
        return []
    path = Path(workspace) / "state" / "event_runtime" / "work" / str(job_id) / "deep_read.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, dict):
        return []
    points: List[str] = []
    for info in sources.values():
        notes = info.get("notes") if isinstance(info, dict) else None
        if not isinstance(notes, dict):
            continue
        transferable = notes.get("transferable")
        rows = transferable if isinstance(transferable, list) else [
            notes.get("findings"), notes.get("method"), notes.get("mechanism")]
        for row in rows:
            point = _clean_note(row)
            if point and point not in points:
                points.append(point)
            if len(points) >= 3:
                return points
    return points


def extract_artifact_points(flow_outputs: Any, limit: int = 3, *,
                            workspace: str = "", job_id: str = "") -> List[str]:
    """Return up to ``limit`` artifact points from the round's node outputs."""

    if not isinstance(flow_outputs, dict):
        return []
    points: List[str] = []
    for node_id in ("message_critic", "compose", "verify", "execute", "source_retrieve",
                    "reflect", "round_plan", "report_decision"):
        node = flow_outputs.get(node_id)
        if not isinstance(node, dict):
            continue
        semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), dict) else node
        candidates = _points_from_value(semantic)
        if not candidates and isinstance(semantic.get("reviews"), list):
            for review in reversed(semantic["reviews"]):
                if isinstance(review, dict):
                    candidates = _points_from_value(review.get("revised_message") or "")
                    if candidates:
                        break
        for point in candidates:
            if point and point not in points:
                points.append(point)
        if len(points) >= limit:
            break
    if len(points) < limit:
        for point in _points_from_deep_read(workspace, job_id):
            if point not in points:
                points.append(point)
            if len(points) >= limit:
                break
    return points[:limit]


def _covered(text: str, point: str) -> bool:
    compact = re.sub(r"[\s。！？!?；;，,、：:\"'“”‘’()（）]+", "", str(text or ""))
    probe = re.sub(r"[\s。！？!?；;，,、：:\"'“”‘’()（）]+", "", point)
    if not probe:
        return True
    return probe[:16] in compact


def enforce_artifact_points(text: str, points: Iterable[str], *, minimum: int = 2) -> str:
    """Append missing artifact points so the bubble must carry them."""

    value = str(text or "")
    cleaned = [_clean_point(point) for point in (points or [])]
    cleaned = [point for point in cleaned if point]
    if not value or len(cleaned) < minimum:
        return value
    missing = [point for point in cleaned if not _covered(value, point)]
    if not missing:
        return value
    lines = "\n".join(f"{index}. {point}" for index, point in enumerate(missing, 1))
    return value.rstrip() + "\n\n" + _HEADER + "\n" + lines


def artifact_points_for(params: Dict[str, Any], limit: int = 3, *,
                        workspace: str = "", job_id: str = "") -> List[str]:
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    return extract_artifact_points(flow_outputs, limit=limit,
                                   workspace=workspace, job_id=job_id)


__all__ = ["artifact_points_for", "enforce_artifact_points", "extract_artifact_points"]
