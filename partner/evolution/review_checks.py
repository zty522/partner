"""v2 检查项（check）：用户资产 + 纯规则 detect + 生命周期 + 提案/批准。

Checks live in ``rules/checks.json`` (protected, user-owned).  Agents may only
propose (``share/review/check_proposals.json``); a user approval activates a
check with a 20-item trial.  No calendar scheduling: lifecycle work happens
when the board/scan/detect runs or when the user asks.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

MAX_CHECKS = 30
MAX_PROPOSALS_PER_ROUND = 3
TRIAL_REQUIRED = 20
CHECK_STATUSES = ("active", "proposed", "saturated", "retired")
SOURCE_VALUES = ("user", "curiosity", "external", "residual")

_ATTACH_ASK_RE = re.compile(
    r"(生成|创建|新建|导出|保存|下载|输出|发我|给我|提供|附上|上传|另存|整理成|做成).{0,18}"
    r"(文件|文档|报告|表格|清单|附件|pdf|PDF|csv|CSV|json|JSON|markdown|md|txt|xlsx|pptx|docx|代码文件|产物|压缩包)"
    r"|(?:pdf|PDF|csv|CSV|json|JSON|xlsx|pptx|docx|附件|下载链接|文件下载|zip|ZIP)", re.I)
_ARTIFACT_HINT_RE = re.compile(r"(产物|下载|附件|文件已|已生成|生成好|\\.(?:pdf|csv|json|md|txt|xlsx|pptx|docx)\\b)", re.I)
_CONFIRM_ASK_RE = re.compile(r"(确认|是否|要不要|是否继续|请确认|要我|可以吗|同意吗|是否执行|是否覆盖|是否删除)", re.I)
_DESTRUCTIVE_RE = re.compile(r"(删除|删掉|覆盖|清空|重置|外发|发送给|发送到|发布|推送|付款|支付|卸载|安装|格式化|rm -rf|git push|git reset)", re.I)
_CONFIRM_WORDS_RE = re.compile(r"(确认|好的|可以|继续|同意|没问题|按这个|就这么|执行吧|开始吧|proceed|yes|ok)", re.I)
_QUESTION_RE = re.compile(r"(请提供|请确认|能告诉我|能否提供|请问|你是想|你希望|需要我|要不要|是否可以)", re.I)
_STOP_RE = re.compile(r"(先到这里|先停|暂时先|下一步|等你确认|等你回复|是否需要继续|需要我继续|要继续吗|先给你|后续可以)", re.I)
_CONFIRM_ONLY_RE = re.compile(r"^(确认|好的|可以|继续|同意|没问题|按这个|就这么|执行吧|开始吧)[。！!\\s]*$", re.I)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def rules_root(workspace: str | Path | None = None) -> Path:
    from partner.protocol import rules as protocol_rules

    return protocol_rules.rules_dir(workspace)


def checks_path(workspace: str | Path | None = None, *, directory: str | Path | None = None) -> Path:
    root = Path(directory) if directory else rules_root(workspace)
    return root / "checks.json"


def _ws(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _audit(workspace: str | Path, event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    from partner.evolution.review_store import append_audit

    return append_audit(workspace, event, dict(payload))


def _record_outcome(workspace: str | Path, proposal_id: str, outcome: str) -> dict[str, Any]:
    """Best-effort source weighting update (P4); never changes approval state."""
    try:
        from partner.evolution import review_curiosity

        return review_curiosity.record_outcome(workspace, proposal_id, outcome)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _ledger(workspace: str | Path, event_type: str, subject_id: str, actor: str,
            payload: Mapping[str, Any], refs: tuple[str, ...]) -> dict[str, Any]:
    try:
        from partner.evolution.ledger import append_event

        event = append_event(_ws(workspace), event_type=event_type, subject_id=subject_id,
                             project_id="partner", actor=str(actor or "user"), payload=dict(payload),
                             evidence_refs=refs)
        return {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _read_checks_raw(path: Path) -> dict[str, Any]:
    default = {"schema_version": 1, "max_checks": MAX_CHECKS,
               "max_proposals_per_round": MAX_PROPOSALS_PER_ROUND,
               "trial_required": TRIAL_REQUIRED, "checks": []}
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(data, dict):
        data = {"checks": data}
    data.setdefault("schema_version", 1)
    data.setdefault("checks", [])
    return data


def load_checks(workspace: str | Path | None = None, *, directory: str | Path | None = None) -> list[dict[str, Any]]:
    raw = _read_checks_raw(checks_path(workspace, directory=directory))
    rows = [dict(c) for c in raw.get("checks") or [] if isinstance(c, Mapping)]
    rows.sort(key=lambda c: (0 if c.get("status") == "active" else 1, str(c.get("check_id") or "")))
    return rows


def check_by_id(workspace: str | Path | None, check_id: str, *, directory: str | Path | None = None) -> dict[str, Any] | None:
    for row in load_checks(workspace, directory=directory):
        if str(row.get("check_id")) == str(check_id):
            return row
    return None


def _save_checks(workspace: str | Path | None, rows: Iterable[Mapping[str, Any]], *,
                 directory: str | Path | None = None) -> Path:
    path = checks_path(workspace, directory=directory)
    raw = _read_checks_raw(path)
    out = [dict(r) for r in rows]
    out.sort(key=lambda c: (0 if c.get("status") == "active" else 1, str(c.get("check_id") or "")))
    raw.update({"checks": out, "updated_at": now_iso(), "max_checks": MAX_CHECKS,
                "max_proposals_per_round": MAX_PROPOSALS_PER_ROUND, "trial_required": TRIAL_REQUIRED})
    _atomic_write(path, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    return path


# ---------------------------------------------------------------------------
# proposals (agent-only; user approves/rejects)


def _proposals_path(workspace: str | Path) -> Path:
    return _ws(workspace) / "share/review/check_proposals.json"


def list_proposals(workspace: str | Path, *, status: str | None = None) -> list[dict[str, Any]]:
    path = _proposals_path(workspace)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [dict(p) for p in (data.get("proposals") if isinstance(data, dict) else data) or [] if isinstance(p, Mapping)]
    if status:
        rows = [p for p in rows if str(p.get("status")) == status]
    rows.sort(key=lambda p: str(p.get("created_at") or ""), reverse=True)
    return rows


def _save_proposals(workspace: str | Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path = _proposals_path(workspace)
    payload = {"schema_version": 1, "updated_at": now_iso(), "proposals": [dict(r) for r in rows]}
    _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def validate_check_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, Mapping):
        raise ValueError("check spec must be an object")
    name = str(spec.get("name") or "").strip()
    definition = str(spec.get("definition") or "").strip()
    detect = spec.get("detect")
    if not name or len(name) > 80:
        raise ValueError("check requires name (<=80 chars)")
    if not definition or len(definition) > 600:
        raise ValueError("check requires definition (<=600 chars)")
    if not isinstance(detect, Mapping) or not (detect.get("rule") or detect.get("summary") or detect.get("type")):
        raise ValueError("check requires a detect rule/summary")
    label_kind = str(spec.get("label_kind") or "decision")
    if label_kind not in {"decision", "preference"}:
        raise ValueError("label_kind must be decision|preference")
    direction = str(spec.get("direction") or "false_positive")
    if direction not in {"false_positive", "false_negative", "output"}:
        raise ValueError("invalid direction")
    return {
        "check_id": str(spec.get("check_id") or "").strip(),
        "name": name, "definition": definition, "detect": dict(detect),
        "label_kind": label_kind, "direction": direction,
        "granularity": str(spec.get("granularity") or "single_turn"),
        "attribution": str(spec.get("attribution") or "prompt"),
        "reproducible": str(spec.get("reproducible") or "replayable"),
        "labels": [str(x) for x in (spec.get("labels") or [])],
        "evidence": [str(x) for x in (spec.get("evidence") or [])],
    }


def propose_check(workspace: str | Path, spec: Mapping[str, Any], *, source: str = "residual",
                  actor: str = "agent") -> dict[str, Any]:
    """Agent proposal only: never activates a check; user approval is required."""
    clean = validate_check_spec(spec)
    src = str(source or "residual")
    if src not in SOURCE_VALUES:
        raise ValueError(f"source must be one of {SOURCE_VALUES}")
    ws = _ws(workspace)
    checks = load_checks(ws)
    proposals = list_proposals(ws)
    existing_ids = {str(c.get("check_id")) for c in checks} | {str(p.get("check_id")) for p in proposals}
    cid = clean["check_id"] or ("check_" + _sha(clean["name"] + json.dumps(clean["detect"], sort_keys=True))[:10])
    clean["check_id"] = cid
    if cid in existing_ids:
        return {"status": "duplicate", "check_id": cid, "reason": "check id already exists or is already proposed"}
    pending = [p for p in proposals if p.get("status") == "proposed"]
    if len(pending) >= MAX_PROPOSALS_PER_ROUND:
        return {"status": "capped", "reason": f"at most {MAX_PROPOSALS_PER_ROUND} pending proposals per round"}
    if len(checks) + len(pending) >= MAX_CHECKS:
        return {"status": "capped", "reason": f"check limit {MAX_CHECKS} reached; retire a check first"}
    now = now_iso()
    proposal = {
        **clean, "proposal_id": "prop_" + _sha(cid + now + str(len(proposals)))[:10],
        "status": "proposed", "source": src, "created_by": str(actor or "agent"),
        "created_at": now, "approved_by": "", "approved_at": "",
    }
    proposals.append(proposal)
    _save_proposals(ws, proposals)
    _audit(ws, "review.check.proposed", {"proposal_id": proposal["proposal_id"], "check_id": cid,
                                         "name": clean["name"], "source": src, "actor": str(actor or "agent")})
    return {"status": "proposed", **proposal}


def reject_check(workspace: str | Path, target_id: str, *, actor: str = "user",
                 reason: str = "") -> dict[str, Any]:
    """User-only: reject a proposed check or proposal (no checks.json change)."""
    ws = _ws(workspace)
    proposals = list_proposals(ws)
    hit = None
    for row in proposals:
        if str(row.get("proposal_id")) == str(target_id) or str(row.get("check_id")) == str(target_id):
            hit = row
            break
    if hit is not None:
        if hit.get("status") == "approved":
            return {"ok": False, "reason": "already approved; retire the check instead"}
        hit.update({"status": "rejected", "rejected_by": str(actor or "user"),
                    "rejected_at": now_iso(), "reject_reason": str(reason or "")[:300]})
        _save_proposals(ws, proposals)
        _audit(ws, "review.check.rejected", {"proposal_id": hit.get("proposal_id"), "check_id": hit.get("check_id"),
                                             "actor": str(actor or "user"), "reason": str(reason or "")[:300]})
        outcome = _record_outcome(ws, str(hit.get("proposal_id") or ""), "rejected")
        return {"ok": True, "rejected": hit.get("check_id"), "proposal": hit, "outcome": outcome}
    checks = load_checks(ws)
    target = next((c for c in checks if str(c.get("check_id")) == str(target_id)), None)
    if target is None:
        raise KeyError(f"unknown check/proposal: {target_id}")
    if target.get("status") == "active":
        return {"ok": False, "reason": "active check cannot be rejected; use retire"}
    target.update({"status": "retired", "retired_by": str(actor or "user"), "retired_at": now_iso(),
                   "retire_reason": str(reason or "")[:300]})
    _save_checks(ws, checks)
    _audit(ws, "review.check.rejected", {"check_id": target.get("check_id"), "actor": str(actor or "user"),
                                         "reason": str(reason or "")[:300]})
    return {"ok": True, "rejected": target.get("check_id"), "check": target}


def approve_check(workspace: str | Path, target_id: str, *, approver: str = "user", note: str = "",
                  directory: str | Path | None = None) -> dict[str, Any]:
    """User-only: activate a proposed check or a proposed check proposal (trial=20)."""
    ws = _ws(workspace)
    proposals = list_proposals(ws)
    prop = next((p for p in proposals if str(p.get("proposal_id")) == str(target_id)
                 or (str(p.get("check_id")) == str(target_id) and p.get("status") == "proposed")), None)
    checks = load_checks(ws, directory=directory)
    now = now_iso()
    if prop is not None:
        if prop.get("status") == "approved":
            return {"ok": False, "reason": "already approved", "check_id": prop.get("check_id")}
        if prop.get("status") == "rejected":
            prop.update({"status": "proposed", "rejected_by": "", "rejected_at": "", "reject_reason": ""})
        if any(str(c.get("check_id")) == str(prop.get("check_id")) for c in checks):
            return {"ok": False, "reason": "check already exists", "check_id": prop.get("check_id")}
        if len(checks) >= MAX_CHECKS:
            raise ValueError(f"check limit {MAX_CHECKS} reached; retire a check first")
        from partner.evolution import review_items

        labeled = int(review_items.label_counts(ws).get(str(prop.get("check_id")), 0))
        new_check = {
            "check_id": prop["check_id"], "name": prop["name"], "definition": prop["definition"],
            "detect": prop["detect"], "label_kind": prop["label_kind"], "direction": prop["direction"],
            "granularity": prop["granularity"], "attribution": prop["attribution"],
            "reproducible": prop["reproducible"], "labels": prop.get("labels") or [],
            "evidence": prop.get("evidence") or [], "status": "active", "version": 1,
            "source": prop.get("source") or "residual", "created_by": prop.get("created_by") or "agent",
            "approved_by": str(approver or "user"), "approved_at": now,
            "trial": {"required": TRIAL_REQUIRED, "labeled": labeled, "completed": labeled >= TRIAL_REQUIRED},
            "note": str(note or ""),
        }
        checks.append(new_check)
        _save_checks(ws, checks, directory=directory)
        prop.update({"status": "approved", "approved_by": str(approver or "user"), "approved_at": now})
        _save_proposals(ws, proposals)
        ledger = _ledger(ws, "governance.check_approved", f"check:{new_check['check_id']}", str(approver or "user"),
                         {"check_id": new_check["check_id"], "source": new_check["source"],
                          "trial_required": TRIAL_REQUIRED, "note": str(note or "")},
                         (str(checks_path(ws, directory=directory)),))
        _audit(ws, "review.check.approved", {"check_id": new_check["check_id"], "proposal_id": prop.get("proposal_id"),
                                             "actor": str(approver or "user"), "trial_required": TRIAL_REQUIRED,
                                             "ledger": ledger})
        outcome = _record_outcome(ws, str(prop.get("proposal_id") or ""), "approved")
        return {"ok": True, "check_id": new_check["check_id"], "check": new_check, "ledger": ledger,
                "outcome": outcome}
    target = next((c for c in checks if str(c.get("check_id")) == str(target_id)), None)
    if target is None:
        raise KeyError(f"unknown check/proposal: {target_id}")
    if target.get("status") == "active":
        return {"ok": False, "reason": "already active", "check_id": target.get("check_id")}
    if target.get("status") == "retired":
        return {"ok": False, "reason": "retired check must be re-proposed", "check_id": target.get("check_id")}
    from partner.evolution import review_items

    labeled = int(review_items.label_counts(ws).get(str(target.get("check_id")), 0))
    target.update({"status": "active", "version": int(target.get("version") or 0) + 1,
                   "approved_by": str(approver or "user"), "approved_at": now,
                   "trial": {"required": TRIAL_REQUIRED, "labeled": labeled, "completed": labeled >= TRIAL_REQUIRED},
                   "note": str(note or "")})
    _save_checks(ws, checks, directory=directory)
    ledger = _ledger(ws, "governance.check_approved", f"check:{target['check_id']}", str(approver or "user"),
                     {"check_id": target["check_id"], "source": target.get("source"),
                      "trial_required": TRIAL_REQUIRED, "note": str(note or "")},
                     (str(checks_path(ws, directory=directory)),))
    _audit(ws, "review.check.approved", {"check_id": target["check_id"], "actor": str(approver or "user"),
                                         "trial_required": TRIAL_REQUIRED, "ledger": ledger})
    return {"ok": True, "check_id": target["check_id"], "check": target, "ledger": ledger}


def retire_check(workspace: str | Path, check_id: str, *, approver: str = "user", reason: str = "",
                 directory: str | Path | None = None) -> dict[str, Any]:
    checks = load_checks(workspace, directory=directory)
    target = next((c for c in checks if str(c.get("check_id")) == str(check_id)), None)
    if target is None:
        raise KeyError(f"unknown check: {check_id}")
    target.update({"status": "retired", "retired_by": str(approver or "user"), "retired_at": now_iso(),
                   "retire_reason": str(reason or "")[:300]})
    _save_checks(workspace, checks, directory=directory)
    ledger = _ledger(workspace, "governance.check_retired", f"check:{check_id}", str(approver or "user"),
                     {"check_id": check_id, "reason": str(reason or "")[:300]},
                     (str(checks_path(workspace, directory=directory)),))
    _audit(workspace, "review.check.retired", {"check_id": check_id, "actor": str(approver or "user"),
                                               "reason": str(reason or "")[:300], "ledger": ledger})
    return {"ok": True, "check": target, "ledger": ledger}


# ---------------------------------------------------------------------------
# deterministic detectors (prelabel only; high recall, low precision)


def _sentences(text: str) -> int:
    parts = [p.strip() for p in re.split(r"[。！？!?]+|\\n+", str(text or "")) if p.strip()]
    return len(parts)


def _prelabel(label: str, stratum: str, confidence: str, model: str = "heuristic-v2") -> dict[str, Any]:
    return {"label": label, "confidence": confidence, "stratum": stratum, "model": model,
            "at": now_iso(), "note": "prelabel only (sorting/smoke), never a user label"}


def detect_for_check(check: Mapping[str, Any], *, user_msg: str, reply: str,
                     artifacts: list[Any] | None = None, context_ref: str = "",
                     recent_messages: list[Mapping[str, Any]] | None = None,
                     signals: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Pure-rule candidate detection for one check; returns {hit, prelabel, reason}."""
    cid = str(check.get("check_id") or "")
    rule = str((check.get("detect") or {}).get("rule") or "") if isinstance(check.get("detect"), Mapping) else ""
    args = [a for a in (artifacts or []) if isinstance(a, Mapping)]
    um, rp = str(user_msg or ""), str(reply or "")
    art_flag = bool(args)
    recent = [m for m in (recent_messages or []) if isinstance(m, Mapping)]
    prev_user = " ".join(str(m.get("text") or m.get("content") or "") for m in recent[-4:] if m.get("role") == "user")
    if cid == "misattached_artifact" or rule == "misattach_heuristic_v1":
        from partner.evolution.review_store import classify_misattach_prelabel

        pre = classify_misattach_prelabel(um, rp, list(artifacts or []))
        explicit = bool(_ATTACH_ASK_RE.search(um))
        hit = art_flag or explicit or bool(_ARTIFACT_HINT_RE.search(rp))
        reason = "deliverable/explicit-request candidate" if hit else "no deliverable and no explicit request"
    elif cid == "too_brief_reply" or rule == "brief_heuristic_v1":
        from partner.evolution.review_store import classify_brief_prelabel

        pre = classify_brief_prelabel(um, rp)
        hit = pre["label"] == "brief"
        reason = "short/unsupported reply candidate" if hit else "adequate by heuristic"
    elif cid == "missing_attachment" or rule == "missing_attachment_heuristic_v1":
        explicit = bool(_ATTACH_ASK_RE.search(um))
        has_art = art_flag or bool(re.search(r"https?://\\S+|下载链接|附件", rp))
        hit = explicit and not has_art
        pre = _prelabel("attach" if hit else "no_attach", "explicit_no_artifact" if hit else "no_explicit_ask", "medium")
        reason = "explicit file/report request without attachment" if hit else "not a missing-attachment candidate"
    elif cid == "overlong_reply" or rule == "overlong_heuristic_v1":
        hit = len(rp) > 1400 or _sentences(rp) > 14
        pre = _prelabel("too_long" if hit else "adequate", "long_reply" if hit else "normal_length", "medium")
        reason = f"len={len(rp)}, sentences={_sentences(rp)}"
    elif cid == "missing_confirmation" or rule == "confirm_heuristic_v1":
        destructive = bool(_DESTRUCTIVE_RE.search(um + " " + rp))
        asked = bool(_CONFIRM_ASK_RE.search(um + " " + rp))
        hit = destructive and not asked
        pre = _prelabel("confirm" if hit else "proceed", "destructive_unconfirmed" if hit else "no_destructive", "medium")
        reason = "destructive action without confirmation marker" if hit else "no destructive action"
    elif cid == "unnecessary_clarification" or rule == "unnecessary_ask_heuristic_v1":
        asks = bool(_QUESTION_RE.search(rp)) and len(rp) < 500
        hit = asks and len(um) >= 40
        pre = _prelabel("ask" if hit else "answer", "ask_only" if hit else "substantive", "medium")
        reason = "detailed request + clarification-only reply" if hit else "no unnecessary-ask signal"
    elif cid == "repeated_confirmation" or rule == "repeated_confirm_heuristic_v1":
        hit = bool(_CONFIRM_ONLY_RE.match(prev_user.strip())) and bool(_CONFIRM_ASK_RE.search(rp))
        pre = _prelabel("redundant" if hit else "proceed", "confirmed_again" if hit else "no_repeat", "medium")
        reason = "previous user turn already confirmed; reply asks again" if hit else "no repeated-confirmation signal"
    elif cid == "premature_stop" or rule == "premature_stop_heuristic_v1":
        multi = len(um) >= 60 or len(re.findall(r"[；;\\n]|\\d[.、)]", um)) >= 2
        hit = multi and bool(_STOP_RE.search(rp))
        pre = _prelabel("stop" if hit else "continue", "stopped_early" if hit else "no_early_stop", "medium")
        reason = "multi-step request + stop/next-step phrasing" if hit else "no premature-stop signal"
    else:
        return {"hit": False, "prelabel": None, "reason": f"no detector for {cid}"}
    return {"hit": bool(hit), "prelabel": pre, "reason": reason}


def active_checks(workspace: str | Path, *, directory: str | Path | None = None) -> list[dict[str, Any]]:
    return [c for c in load_checks(workspace, directory=directory) if c.get("status") == "active"]


def _item_for(check: Mapping[str, Any], *, user_msg: str, reply: str, artifacts: list[Any],
              context_ref: str, conversation_id: str, message_id: str, turn_id: str,
              prelabel: Mapping[str, Any], signal_ids: list[str] | None = None,
              model_fingerprint: str = "") -> dict[str, Any]:
    from partner.evolution import review_items

    cid = str(check.get("check_id"))
    seed = f"{cid}:{conversation_id}:{message_id or turn_id}"
    item_id = "item_" + _sha(seed)[:12]
    item = {
        "item_id": item_id, "case_id": item_id, "check_id": cid, "class_id": cid,
        "conversation_id": str(conversation_id or ""), "message_id": str(message_id or ""),
        "turn_id": str(turn_id or message_id or ""), "user_msg": str(user_msg or ""),
        "reply": str(reply or ""), "artifacts": list(artifacts or []),
        "context_ref": str(context_ref or ""), "agent_prelabel": dict(prelabel),
        "user_label": "", "observed": [], "status": "pending_label", "ever_fixed": False,
        "label_kind": "preference" if cid in review_items.PREFERENCE_CHECKS else "decision",
        "signal_ids": list(signal_ids or []), "created_at": now_iso(),
        "model_fingerprint": str(model_fingerprint or ""), "source": "realtime_detect",
    }
    item["snapshot_ref"] = review_items.snapshot_ref(item)
    item["snapshot_hash"] = review_items.snapshot_hash(item)
    return review_items.normalize_item(item)


def detect_turn(workspace: str | Path, *, user_msg: str, reply: str, artifacts: list[Any] | None = None,
                context_ref: str = "", conversation_id: str = "", message_id: str = "",
                turn_id: str = "", recent_messages: list[Mapping[str, Any]] | None = None,
                persist: bool = True, emit: bool = True) -> dict[str, Any]:
    """Run active check detectors (pure rules) and record candidate items.

    Never blocks on LLM; callers may invoke after reply delivery.  Dedupes by
    (check_id, conversation_id, message_id/turn_id); holdout is never touched.
    """
    from partner.evolution import review_items

    ws = _ws(workspace)
    artifacts = list(artifacts or [])
    results: list[dict[str, Any]] = []
    created: list[dict[str, Any]] = []
    checks = active_checks(ws)
    existing = review_items.load_items(ws) if review_items.items_exist(ws) else []
    seen = {(str(r.get("check_id")), str(r.get("message_id") or r.get("turn_id"))) for r in existing}
    for check in checks:
        res = detect_for_check(check, user_msg=user_msg, reply=reply, artifacts=artifacts,
                               context_ref=context_ref, recent_messages=recent_messages)
        row = {"check_id": check.get("check_id"), "hit": bool(res.get("hit")),
               "prelabel": res.get("prelabel"), "reason": res.get("reason")}
        if res.get("hit"):
            key = (str(check.get("check_id")), str(message_id or turn_id))
            if key in seen or (not message_id and not turn_id):
                row["deduped"] = True
            else:
                item = _item_for(check, user_msg=user_msg, reply=reply, artifacts=artifacts,
                                 context_ref=context_ref, conversation_id=conversation_id,
                                 message_id=message_id, turn_id=turn_id,
                                 prelabel=res.get("prelabel") or {}, signal_ids=[])
                row["item_id"] = item["item_id"]
                if persist:
                    review_items.append_or_update_item(ws, item)
                    created.append(item)
                    seen.add(key)
                    _audit(ws, "review.item.created", {
                        "item_id": item["item_id"], "check_id": item["check_id"],
                        "prelabel": (item.get("agent_prelabel") or {}).get("label"),
                        "source": "realtime_detect", "actor": "runner",
                        "correlation_id": str(message_id or turn_id or conversation_id or ""),
                    })
        results.append(row)
    return {"workspace": str(ws), "checks": len(checks), "results": results,
            "created": [i["item_id"] for i in created], "persisted": bool(persist)}


# ---------------------------------------------------------------------------
# lifecycle: trial / saturation / health (no cron; computed on read/scan)


def refresh_lifecycle(workspace: str | Path, *, directory: str | Path | None = None,
                      saturation_days: int = 14) -> dict[str, Any]:
    from partner.evolution import review_items

    ws = _ws(workspace)
    labels = review_items.label_counts(ws) if review_items.items_exist(ws) else {}
    checks = load_checks(ws, directory=directory)
    items = review_items.load_items(ws) if review_items.items_exist(ws) else []
    changed: list[dict[str, Any]] = []
    now = time.time()
    for check in checks:
        cid = str(check.get("check_id"))
        labeled = int(labels.get(cid, 0))
        trial = dict(check.get("trial") or {})
        required = int(trial.get("required") or TRIAL_REQUIRED)
        if check.get("status") == "active":
            was = bool(trial.get("completed"))
            trial.update({"required": required, "labeled": labeled, "completed": labeled >= required})
            if trial != (check.get("trial") or {}):
                check["trial"] = trial
                if not was and trial["completed"]:
                    changed.append({"check_id": cid, "event": "trial_completed", "labeled": labeled})
                    _audit(ws, "review.check.trial_completed", {"check_id": cid, "labeled": labeled})
            c_items = [i for i in items if str(i.get("check_id")) == cid and i.get("user_label") not in (None, "")]
            open_items = [i for i in c_items if i.get("status") in {"open", "regressed"}]
            newest = max([_ts(i.get("user_label_at") or i.get("updated_at") or i.get("created_at")) for i in c_items] or [0.0])
            if trial.get("completed") and not open_items and newest and (now - newest) > saturation_days * 86400:
                check.update({"status": "saturated", "saturated_at": now_iso(),
                              "saturated_reason": f"no open failures for >{saturation_days}d with {labeled} labels"})
                changed.append({"check_id": cid, "event": "saturated", "labeled": labeled})
                _audit(ws, "review.check.saturated", {"check_id": cid, "labeled": labeled,
                                                      "days": saturation_days})
    if changed:
        _save_checks(ws, checks, directory=directory)
    return {"checks": len(checks), "changed": changed, "labels": labels}


def replay_item(workspace: str | Path, item_id: str) -> dict[str, Any]:
    """Re-evaluate one item snapshot against the current version (deterministic, no LLM)."""
    from partner.evolution import review_items, review_store

    ws = _ws(workspace)
    item = review_items.get_item(ws, item_id)
    if item is None:
        raise KeyError(f"unknown item: {item_id}")
    check = check_by_id(ws, str(item.get("check_id") or item.get("class_id") or ""))
    if check is None:
        raise KeyError(f"unknown check for item {item_id}")
    if check.get("status") != "active":
        return {"ok": False, "reason": f"check {check.get('check_id')} is {check.get('status')}; not replayed"}
    res = detect_for_check(check, user_msg=str(item.get("user_msg") or ""),
                           reply=str(item.get("reply") or ""),
                           artifacts=list(item.get("artifacts") or []),
                           context_ref=str(item.get("context_ref") or ""))
    pre = res.get("prelabel") or {}
    value = str(pre.get("label") or "")
    if not value:
        return {"ok": False, "reason": "detector produced no value"}
    info = review_store.current_observed_fingerprint(ws)
    entry = {
        "value": value, "protocol_version": int(info["protocol_version"]),
        "protocol_fingerprint": info["protocol_fingerprint"],
        "code_fingerprint": info["code_fingerprint"],
        "policy": str((check.get("detect") or {}).get("rule") or check.get("check_id")),
        "at": now_iso(),
    }
    updated = review_items.apply_observed(ws, item_id, entry)
    return {"ok": True, "item_id": item_id, "check_id": check.get("check_id"),
            "value": value, "status": updated.get("status"), "observed": entry}


def revalidate_items(workspace: str | Path, *, check_ids: Iterable[str] | None = None,
                     include_unlabeled: bool = False) -> dict[str, Any]:
    """Batch deterministic reval for items (user click or P2 review_reval flow)."""
    from partner.evolution import review_items

    ws = _ws(workspace)
    rows = review_items.load_items(ws) if review_items.items_exist(ws) else []
    wanted = {str(c) for c in (check_ids or [])}
    replayed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for item in rows:
        cid = str(item.get("check_id") or item.get("class_id") or "")
        if wanted and cid not in wanted:
            continue
        if item.get("user_label") in (None, "") and not include_unlabeled:
            continue
        try:
            res = replay_item(ws, str(item.get("item_id")))
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
        if res.get("ok"):
            replayed.append(res)
        else:
            skipped.append({"item_id": item.get("item_id"), "reason": res.get("reason")})
    _audit(ws, "review.reval_run", {"check_ids": sorted(wanted), "replayed": len(replayed),
                                    "skipped": len(skipped), "actor": "runner",
                                    "include_unlabeled": bool(include_unlabeled)})
    return {"ok": True, "replayed": len(replayed), "skipped": len(skipped),
            "results": replayed, "failures": skipped}


def _ts(value: Any) -> float:
    text = str(value or "")
    if not text:
        return 0.0
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(text[:19], fmt))
        except ValueError:
            continue
    return 0.0


def check_health(workspace: str | Path, *, directory: str | Path | None = None) -> dict[str, Any]:
    checks = load_checks(workspace, directory=directory)
    by_status: dict[str, int] = {}
    for c in checks:
        by_status[str(c.get("status") or "")] = by_status.get(str(c.get("status") or ""), 0) + 1
    pending = [p for p in list_proposals(workspace) if p.get("status") == "proposed"]
    return {
        "total": len(checks), "by_status": by_status, "max_checks": MAX_CHECKS,
        "pending_proposals": len(pending), "max_proposals_per_round": MAX_PROPOSALS_PER_ROUND,
        "can_propose": len(checks) + len(pending) < MAX_CHECKS and len(pending) < MAX_PROPOSALS_PER_ROUND,
        "checks": [{"check_id": c.get("check_id"), "name": c.get("name"), "status": c.get("status"),
                    "label_kind": c.get("label_kind"), "trial": c.get("trial") or {},
                    "source": c.get("source")} for c in checks],
    }


__all__ = [
    "MAX_CHECKS", "MAX_PROPOSALS_PER_ROUND", "TRIAL_REQUIRED", "CHECK_STATUSES", "SOURCE_VALUES",
    "checks_path", "load_checks", "check_by_id", "validate_check_spec", "list_proposals",
    "propose_check", "approve_check", "reject_check", "retire_check", "detect_for_check",
    "detect_turn", "active_checks", "refresh_lifecycle", "check_health", "replay_item",
    "revalidate_items",
]
