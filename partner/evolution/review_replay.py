"""Deterministic current-version replay engine for protocol-evolve (T6).

Historical snapshots/labels never change.  Replay re-evaluates the *same
snapshot* under the *current* user-approved protocol version + policy code and
appends an ``observed`` entry keyed by version/fingerprint.  When the protocol
or policy code changes, old observations no longer match the current
fingerprint → the case becomes ``needs_review`` until replayed.  Unreplayable
cases are marked, never silently dropped.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from partner.evolution import review_store as store

POLICY_REVISION = "review-policy-v1-20261215"

_ATTACH_REQUEST_RE = re.compile(
    r"(生成|创建|新建|写|导出|保存|下载|输出|发我|给我|提供|附上|上传|另存).{0,16}"
    r"(文件|文档|报告|表格|清单|附件|pdf|PDF|csv|CSV|json|JSON|markdown|md|txt|xlsx|pptx|docx|代码文件|产物)"
    r"|(?:pdf|PDF|csv|CSV|json|JSON|xlsx|pptx|docx|附件|下载链接|文件下载)", re.I)
_SENTENCE_RE = re.compile(r"[。！？!?.\n]+")


def _explicit_attach_request(user_msg: str) -> bool:
    return bool(_ATTACH_REQUEST_RE.search(str(user_msg or "")))


def _sentences(text: str) -> int:
    return len([part for part in _SENTENCE_RE.split(str(text or "")) if part.strip()])


def decide_attach(snapshot: Mapping[str, Any], active_rules: list[Mapping[str, Any]] | None = None) -> str:
    """Return 'attach' or 'no_attach' under current protocol rules.

    - protocol v0 / no approved artifact_policy: baseline behavior is the
      recorded snapshot (attached iff the historical reply had artifacts).
    - approved artifact_policy: attach only when the user explicitly requested
      a file/artifact; otherwise no_attach (rule 1/2).
    """

    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    rules = [str(rule.get("id") or "") for rule in (active_rules or []) if isinstance(rule, Mapping)]
    user_msg = str(snapshot.get("user_msg") or "")
    artifacts = snapshot.get("artifacts") if isinstance(snapshot.get("artifacts"), list) else []
    if "artifact_policy" in rules:
        return "attach" if _explicit_attach_request(user_msg) else "no_attach"
    return "attach" if artifacts else "no_attach"


def decide_reply_shape(snapshot: Mapping[str, Any], active_rules: list[Mapping[str, Any]] | None = None) -> str:
    """Return 'brief' or 'adequate' under current protocol rules."""

    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    rules = [str(rule.get("id") or "") for rule in (active_rules or []) if isinstance(rule, Mapping)]
    reply = str(snapshot.get("reply") or "")
    sentences = _sentences(reply)
    length = len(reply.strip())
    if "reply_shape" in rules:
        return "adequate" if (sentences >= 2 and length >= 40) else "brief"
    return "adequate" if (sentences >= 2 and length >= 60) else "brief"


def _snapshot_for(case: Mapping[str, Any]) -> dict[str, Any]:
    snap = case.get("snapshot") if isinstance(case.get("snapshot"), Mapping) else {}
    if snap:
        return dict(snap)
    return {"user_msg": case.get("user_msg") or "", "reply": case.get("reply") or "",
            "artifacts": case.get("artifacts") or [], "context_ref": case.get("context_ref") or ""}


def replay_case(workspace: str | Path, case: Mapping[str, Any], *,
                protocol: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Compute the observed entry for one case (pure calculation)."""

    info = dict(protocol) if protocol else store.protocol_info(workspace)
    class_id = str(case.get("class_id") or "")
    snapshot = _snapshot_for(case)
    if not snapshot.get("user_msg") or not snapshot.get("reply"):
        return {"unreplayable": True, "reason": "snapshot missing user_msg or reply"}
    active = info.get("active_rules") or []
    if class_id == "misattached_artifact":
        value = decide_attach(snapshot, active)
        policy = "artifact-attach-v1"
    elif class_id == "too_brief_reply":
        value = decide_reply_shape(snapshot, active)
        policy = "reply-shape-v1"
    else:
        return {"unreplayable": True, "reason": f"no deterministic replay policy for class {class_id!r}"}
    return {
        "unreplayable": False,
        "observed": {
            "protocol_version": int(info.get("protocol_version", 0)),
            "protocol_fingerprint": str(info.get("protocol_fingerprint") or ""),
            "code_fingerprint": store._code_policy_fingerprint(),
            "policy": policy,
            "value": value,
            "at": store.now_iso(),
        },
    }


def replay_cases(workspace: str | Path, *, class_id: str | None = None,
                 case_ids: list[str] | None = None) -> dict[str, Any]:
    """Replay main (non-holdout) cases with the current protocol version."""

    protocol = store.protocol_info(workspace)
    rows = store.load_cases(workspace, class_id=class_id)
    wanted = set(case_ids or [])
    stats = {"checked": 0, "replayed": 0, "unreplayable": 0, "fixed": 0, "open": 0,
             "regressed": 0, "needs_review": 0, "pending_label": 0, "protocol_version": protocol["protocol_version"]}
    for row in rows:
        if wanted and row.get("case_id") not in wanted:
            continue
        stats["checked"] += 1
        result = replay_case(workspace, row, protocol=protocol)
        if result.get("unreplayable"):
            stats["unreplayable"] += 1
            updated = store.apply_replay_result(workspace, row["case_id"], {}, unreplayable=True,
                                                 reason=result.get("reason", ""))
        else:
            stats["replayed"] += 1
            updated = store.apply_replay_result(workspace, row["case_id"], result["observed"], unreplayable=False)
        status = str(updated.get("status") or "")
        if status in stats:
            stats[status] += 1
    stamp = {"last_reviewed_at": store.now_iso(),
             "protocol_version": protocol["protocol_version"],
             "protocol_fingerprint": protocol["protocol_fingerprint"],
             "case_ids": sorted(wanted) if wanted else None,
             "stats": stats}
    store._write_private(store.review_root(workspace) / "last_review.json",
                         json.dumps(stamp, ensure_ascii=False, indent=2) + "\n")
    store.append_audit(workspace, "replay_run", {"stats": stats, "protocol_version": protocol["protocol_version"]})
    return stamp


def replay_holdout(workspace: str | Path, *, class_id: str | None = None) -> dict[str, Any]:
    """Evaluator-only replay of holdout cases; never exposed to page/prompt."""

    protocol = store.protocol_info(workspace)
    rows = store.load_holdout(workspace, class_id=class_id)
    results = []
    for row in rows:
        result = replay_case(workspace, row, protocol=protocol)
        value = None if result.get("unreplayable") else result["observed"]["value"]
        results.append({"case_id": row.get("case_id"), "class_id": row.get("class_id"),
                        "observed": value, "user_label": row.get("user_label"),
                        "unreplayable": bool(result.get("unreplayable"))})
    return {"protocol_version": protocol["protocol_version"], "count": len(results),
            "replayed": sum(1 for r in results if not r["unreplayable"]), "results": results}


def protocol_or_code_changed(workspace: str | Path, case: Mapping[str, Any]) -> bool:
    """True when a labelled case's latest observed entry is stale."""

    if case.get("user_label") in (None, ""):
        return False
    return store.status_for(case, workspace=workspace) in {"needs_review", "unreplayable"}


__all__ = ["POLICY_REVISION", "decide_attach", "decide_reply_shape", "protocol_or_code_changed",
           "replay_case", "replay_cases", "replay_holdout"]
