"""Review-layer store for protocol-evolve (T2/T3/T5/T6/T12/T14).

Design rules (see docs-local/evidence/20261215-protocol-evolve/TASKGRAPH.md):
- Single data root: ``partner_workspace/share/review/``.
- Snapshots and user labels are immutable once confirmed; only ``observed`` is
  recomputed by the replay engine.
- Holdout cases live only under ``holdout/`` and are never loaded by page,
  prompt or agent-context helpers (only ``load_holdout`` for evaluator paths).
- Protocol version/hash comes from the user-owned ``rules/protocol.json`` and
  ``partner/protocol/rules.py`` (never a second protocol file).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping

from partner.evolution import user_signals
from partner.protocol import rules as protocol_rules

REVIEW_REL = Path("share") / "review"
CASE_SETS_REL = REVIEW_REL / "case_sets"
HOLDOUT_REL = REVIEW_REL / "holdout"
AUDIT_REL = REVIEW_REL / "audit.jsonl"
LABELS_MANIFEST_REL = REVIEW_REL / "labels_manifest.json"
HOLDOUT_MANIFEST_REL = HOLDOUT_REL / "MANIFEST.json"
CONFIG_REL = REVIEW_REL / "config.json"
LOOP_STATE_REL = REVIEW_REL / "loop_state.json"

CASE_FIELDS = (
    "case_id", "turn_id", "user_msg", "context_ref", "reply", "artifacts",
    "user_label", "agent_prelabel", "observed", "status", "class_id",
)
CASE_STATUSES = ("pending_label", "open", "fixed", "regressed", "needs_review", "unreplayable")
CLASS_DEFS = (
    {
        "class_id": "misattached_artifact", "name": "误附产物", "kind": "decision",
        "description": "用户只问问题、没要文件，却被附加了产物/下载链接，或正文出现工作产物提示。",
        "metric": "misattach_rate", "metric_direction": "lower_is_better",
        "impact": 0.9, "testability": 0.9,
        "labels": ["attach", "no_attach"],
        "prelabel_labels": ["attach", "no_attach"],
        "case_set": "case_sets/misattached_artifact-v1.jsonl",
        "holdout_set": "holdout/misattached_artifact-holdout-v1.jsonl",
        "failure_definition": "label=no_attach 且 observed=attach 计一次误附；分母为用户确认案例数（attach+no_attach）。",
    },
    {
        "class_id": "too_brief_reply", "name": "回复太简略", "kind": "output",
        "description": "回答少于必要句子/缺少依据，用户需要重问或追问。",
        "metric": "brief_rate", "metric_direction": "lower_is_better",
        "impact": 0.7, "testability": 0.8,
        "labels": ["brief", "adequate"],
        "prelabel_labels": ["brief", "adequate"],
        "case_set": "case_sets/too_brief_reply-v1.jsonl",
        "holdout_set": "holdout/too_brief_reply-holdout-v1.jsonl",
        "failure_definition": "label=brief 且 observed=adequate? 否：label=brief 且 observed=brief 表示仍失败；observed=adequate 表示已修复。",
    },
    {
        "class_id": "unnecessary_clarification", "name": "没必要地追问", "kind": "decision",
        "description": "问题已足够明确，却先反问用户而不给答案/不执行。",
        "metric": "unnecessary_ask_rate", "metric_direction": "lower_is_better",
        "impact": 0.7, "testability": 0.6,
        "labels": ["ask", "answer"],
        "prelabel_labels": ["ask", "answer"],
        "case_set": "case_sets/unnecessary_clarification-v1.jsonl",
        "holdout_set": "holdout/unnecessary_clarification-holdout-v1.jsonl",
        "failure_definition": "label=answer 且 observed=ask。",
    },
    {
        "class_id": "missing_confirmation", "name": "该确认没确认", "kind": "decision",
        "description": "涉及覆盖/删除/外发/不可逆动作时，未确认就执行。",
        "metric": "missing_confirm_rate", "metric_direction": "lower_is_better",
        "impact": 0.8, "testability": 0.6,
        "labels": ["confirm", "proceed"],
        "prelabel_labels": ["confirm", "proceed"],
        "case_set": "case_sets/missing_confirmation-v1.jsonl",
        "holdout_set": "holdout/missing_confirmation-holdout-v1.jsonl",
        "failure_definition": "label=confirm 且 observed=proceed。",
    },
)
CLASS_BY_ID = {item["class_id"]: item for item in CLASS_DEFS}

DEFAULT_CONFIG = {
    "max_classes_per_round": 3,
    "trigger_min_confirmed_cases": 20,
    "max_rounds_per_day": 6,
    "max_minutes_per_day": 60,
    "max_model_calls_per_day": 300,
    "stop_after_no_supported_rounds": 2,
    "nightly_reeval": False,
    "high_priority_min": 0.3,
    "note": "No calendar scheduling: trigger = weekly? no — accumulate >=20 confirmed cases or user clicks run once. Stop = 2 no-supported rounds / no high-priority class / budget exhausted.",
}

_ATTACH_RE = re.compile(
    r"(生成|创建|新建|写|导出|保存|下载|输出|发我|给我|提供|附上|上传|另存).{0,16}"
    r"(文件|文档|报告|表格|清单|附件|pdf|PDF|csv|CSV|json|JSON|markdown|md|txt|xlsx|pptx|docx|代码文件|产物)"
    r"|(?:pdf|PDF|csv|CSV|json|JSON|xlsx|pptx|docx|附件|下载链接|文件下载)", re.I)
_BOUNDARY_RE = re.compile(r"(报告|表格|清单|列表|整理|总结|分析|代码|方案|计划|导出|输出)", re.I)
_CORRECTION_RE = re.compile(r"(不对|不是这样|错了|我说的是|你搞错| misunderstanding|重来|重新回答|重新做)", re.I)
_REASK_RE = re.compile(r"(再问|重问|还是没|没回答|你没回答|没有回答|答非所问|没说到)", re.I)
_DISSAT_RE = re.compile(r"(不满意|太短|太简略|不用附|别附|不要附|我没要|不需要文件|别给文件|太长|太啰嗦)", re.I)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def review_root(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / REVIEW_REL


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _sanitize_text(text: Any, *, limit: int = 400) -> str:
    value = user_signals._sanitize(str(text or ""))  # shared redaction rules
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return value


def _safe_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for value in values:
        name = Path(str(value)).name if "/" in str(value) or "\\" in str(value) else str(value)
        name = user_signals._sanitize(name)[:120]
        if name:
            out.append(name)
    return sorted(dict.fromkeys(out))[:20]


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def protocol_info(workspace: str | Path) -> dict[str, Any]:
    """Current user-owned protocol version + active rule hashes/fingerprint."""

    root = protocol_rules.rules_dir(workspace)
    state = protocol_rules.protocol_state(root)
    active = protocol_rules.active_rules(root)
    fingerprint = _sha256_text(json.dumps(
        {"protocol_version": state["protocol_version"],
         "approved_rules": sorted(state["approved_rules"]),
         "rule_hashes": {rule.id: rule.sha256 for rule in active}},
        sort_keys=True, ensure_ascii=False))
    return {
        "protocol_version": int(state["protocol_version"]),
        "approved_rules": list(state["approved_rules"]),
        "active_rules": [rule.as_dict() for rule in active],
        "rules_dir": str(root),
        "protocol_path": str(root / "protocol.json"),
        "protocol_fingerprint": fingerprint,
    }


def _code_policy_fingerprint() -> str:
    """Fingerprint of the deterministic replay policy code (T6 code-change trigger)."""

    try:
        import inspect
        from partner.evolution import review_replay

        source = "".join(inspect.getsource(fn) for fn in (
            review_replay.decide_attach, review_replay.decide_reply_shape))
        return _sha256_text(review_replay.POLICY_REVISION + source)
    except Exception:  # noqa: BLE001
        return "policy-unavailable"


def current_observed_fingerprint(workspace: str | Path) -> dict[str, str]:
    info = protocol_info(workspace)
    return {"protocol_version": str(info["protocol_version"]),
            "protocol_fingerprint": info["protocol_fingerprint"],
            "code_fingerprint": _code_policy_fingerprint()}


# ---------------------------------------------------------------------------
# audit chain / manifests


def append_audit(workspace: str | Path, event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(workspace).expanduser() / AUDIT_REL
    prev = ""
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in reversed(lines):
                try:
                    prev = str(json.loads(line).get("hash") or "")
                    break
                except ValueError:
                    continue
        except OSError:
            pass
    row = {"at": now_iso(), "event": str(event), "payload": dict(payload), "prev_hash": prev}
    row["hash"] = _sha256_text(json.dumps(row, ensure_ascii=False, sort_keys=True))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def verify_audit_chain(workspace: str | Path) -> dict[str, Any]:
    path = Path(workspace).expanduser() / AUDIT_REL
    if not path.is_file():
        return {"ok": True, "events": 0, "errors": []}
    errors: list[str] = []
    prev = ""
    count = 0
    for index, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            errors.append(f"line {index}: bad json")
            continue
        count += 1
        if str(row.get("prev_hash") or "") != prev:
            errors.append(f"line {index}: prev_hash mismatch")
        body = {k: v for k, v in row.items() if k != "hash"}
        if _sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True)) != row.get("hash"):
            errors.append(f"line {index}: hash mismatch")
        prev = str(row.get("hash") or "")
    return {"ok": not errors, "events": count, "errors": errors}


def cases_hash(workspace: str | Path, *, include_holdout: bool = False) -> str:
    digest = hashlib.sha256()
    root = review_root(workspace)
    paths = sorted((root / "case_sets").glob("*.jsonl")) if (root / "case_sets").is_dir() else []
    if include_holdout and (root / "holdout").is_dir():
        paths += sorted(p for p in (root / "holdout").glob("*.jsonl"))
    for path in paths:
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def confirmed_labels(workspace: str | Path) -> dict[str, Any]:
    labels: dict[str, Any] = {}
    for case in load_cases(workspace):
        if case.get("user_label") is not None and case.get("user_label") != "":
            labels[case["case_id"]] = {
                "label": case["user_label"],
                "at": case.get("user_label_at", ""),
                "label_source": case.get("label_source", ""),
            }
    return labels


def write_labels_manifest(workspace: str | Path, *, by: str = "review_api") -> dict[str, Any]:
    labels = confirmed_labels(workspace)
    body = {"count": len(labels), "labels": labels,
            "labels_sha256": _sha256_text(json.dumps(labels, ensure_ascii=False, sort_keys=True)),
            "written_at": now_iso(), "written_by": by}
    _write_private(Path(workspace).expanduser() / LABELS_MANIFEST_REL,
                   json.dumps(body, ensure_ascii=False, indent=2) + "\n")
    return body


# ---------------------------------------------------------------------------
# config / classes / cases


def load_config(workspace: str | Path) -> dict[str, Any]:
    data = read_json(Path(workspace).expanduser() / CONFIG_REL, {})
    config = dict(DEFAULT_CONFIG)
    if isinstance(data, Mapping):
        for key in DEFAULT_CONFIG:
            if key in data:
                config[key] = data[key]
    return config


def ensure_config(workspace: str | Path) -> dict[str, Any]:
    path = Path(workspace).expanduser() / CONFIG_REL
    if not path.is_file():
        _write_private(path, json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n")
    return load_config(workspace)


def _load_classes_raw(workspace: str | Path) -> dict[str, Any]:
    return read_json(review_root(workspace) / "classes.json", {}) or {}


def load_classes(workspace: str | Path) -> list[dict[str, Any]]:
    raw = _load_classes_raw(workspace)
    rows = raw.get("classes") if isinstance(raw, Mapping) else None
    return [dict(row) for row in rows] if isinstance(rows, list) else []


def build_classes(workspace: str | Path, *, case_counts: Mapping[str, int] | None = None,
                  signal_counts: Mapping[str, int] | None = None) -> dict[str, Any]:
    counts = dict(case_counts or {})
    signals = dict(signal_counts or {})
    max_count = max([1] + list(counts.values()))
    rows = []
    for item in CLASS_DEFS:
        cid = item["class_id"]
        count = int(counts.get(cid, 0))
        freq = round(count / max_count, 4)
        priority = round(freq * float(item["impact"]) * float(item["testability"]), 4)
        rows.append({
            **{k: item[k] for k in ("class_id", "name", "kind", "description", "metric",
                                    "metric_direction", "impact", "testability", "labels",
                                    "prelabel_labels", "case_set", "holdout_set", "failure_definition")},
            "candidate_cases": count,
            "signal_count": int(signals.get(cid, 0)),
            "frequency": freq,
            "priority": priority,
            "priority_formula": "frequency_norm * impact * testability",
            "rank": 0,
            "status": "candidate",
            "selected_for_round": False,
        })
    rows.sort(key=lambda row: (-row["priority"], -row["candidate_cases"], row["class_id"]))
    for index, row in enumerate(rows, 1):
        row["rank"] = index
    payload = {
        "schema_version": 1,
        "ordering": "priority = frequency_norm * impact * testability (desc); frequency_norm = candidate_cases / max(candidate_cases)",
        "classes": rows,
        "updated_at": now_iso(),
        "max_classes_per_round": DEFAULT_CONFIG["max_classes_per_round"],
        "note": "agent-proposed failure classes; user selects up to 3 for a round; classes are not approved labels.",
    }
    _write_private(review_root(workspace) / "classes.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return payload


def _case_paths(workspace: str | Path, class_id: str | None = None) -> list[Path]:
    root = review_root(workspace)
    if class_id:
        path = root / "case_sets" / f"{class_id}-v1.jsonl"
        return [path] if path.is_file() else []
    folder = root / "case_sets"
    return sorted(folder.glob("*.jsonl")) if folder.is_dir() else []


def load_cases(workspace: str | Path, *, class_id: str | None = None) -> list[dict[str, Any]]:
    """Load main case sets only.  Holdout is deliberately never included here."""
    from partner.evolution import review_items

    if review_items.items_exist(workspace):
        return review_items.load_items(workspace, class_id=class_id)
    rows: list[dict[str, Any]] = []
    for path in _case_paths(workspace, class_id):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                row.setdefault("class_id", path.stem.rsplit("-v", 1)[0])
                rows.append(row)
    return rows


def load_holdout(workspace: str | Path, *, class_id: str | None = None) -> list[dict[str, Any]]:
    """Evaluator-only holdout loader.  Never call from prompt/agent/page paths."""

    root = review_root(workspace) / "holdout"
    paths = [root / f"{class_id}-holdout-v1.jsonl"] if class_id else sorted(root.glob("*-holdout-v1.jsonl"))
    rows: list[dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    row.setdefault("class_id", path.stem.replace("-holdout-v1", ""))
                    rows.append(row)
    return rows


def _write_cases(workspace: str | Path, class_id: str, rows: Iterable[Mapping[str, Any]],
                 *, holdout: bool = False) -> Path:
    root = review_root(workspace)
    if not holdout:
        from partner.evolution import review_items

        if review_items.items_exist(workspace):
            return review_items.replace_class_items(workspace, class_id, rows)
    folder = root / ("holdout" if holdout else "case_sets")
    name = f"{class_id}-holdout-v1.jsonl" if holdout else f"{class_id}-v1.jsonl"
    path = folder / name
    text = "".join(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    _write_private(path, text)
    if holdout:
        files = []
        for item in sorted(folder.glob("*.jsonl")):
            files.append({"path": item.name, "bytes": item.stat().st_size,
                          "sha256": _sha256_file(item), "mode": oct(item.stat().st_mode & 0o777)})
        manifest = {"schema_version": 1, "files": files, "updated_at": now_iso(),
                    "note": "holdout is evaluator-only; not for page/prompt/agent context"}
        _write_private(folder / "MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return path


def status_for(case: Mapping[str, Any], *, protocol: Mapping[str, Any] | None = None,
               workspace: str | Path | None = None) -> str:
    """Derive the state machine value for one case (pure helper)."""

    if case.get("unreplayable"):
        return "unreplayable"
    label = case.get("user_label")
    if label in (None, ""):
        return "pending_label"
    observed = case.get("observed") if isinstance(case.get("observed"), list) else []
    info = dict(protocol) if protocol else (protocol_info(workspace) if workspace is not None else {})
    version = info.get("protocol_version")
    fp = info.get("protocol_fingerprint")
    code_fp = _code_policy_fingerprint()
    current = None
    for entry in observed:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("protocol_version") == version and entry.get("protocol_fingerprint") == fp \
                and entry.get("code_fingerprint") == code_fp:
            current = entry
    if current is None:
        return "needs_review"
    value = str(current.get("value") or "")
    ever_fixed = bool(case.get("ever_fixed"))
    if value == str(label):
        return "fixed"
    if ever_fixed:
        return "regressed"
    return "open"


def _annotate_status(case: dict[str, Any], *, label: str = "",
                     workspace: str | Path | None = None) -> dict[str, Any]:
    value = status_for(case, workspace=workspace)
    case["status"] = value
    if label:
        case["status_reason"] = label
    return case


def label_case(workspace: str | Path, case_id: str, label: str, *,
               source: str = "user", note: str = "") -> dict[str, Any]:
    """Set a user label exactly once (user_label becomes read-only)."""

    rows = load_cases(workspace)
    target = next((row for row in rows if row.get("case_id") == case_id), None)
    if target is None:
        raise KeyError(f"unknown case: {case_id}")
    allowed = list((CLASS_BY_ID.get(str(target.get("class_id")), {}) or {}).get("labels") or [])
    if allowed and label not in allowed:
        raise ValueError(f"label must be one of {allowed}")
    if target.get("user_label") not in (None, ""):
        raise PermissionError("user_label is read-only after confirmation")
    target["user_label"] = str(label)
    target["user_label_at"] = now_iso()
    target["label_source"] = str(source)
    target["label_note"] = _sanitize_text(note, limit=200) if note else ""
    if target.get("agent_prelabel") and isinstance(target["agent_prelabel"], Mapping):
        pre_at = str(target["agent_prelabel"].get("at") or "")
        target["prelabel_before_label"] = bool(pre_at and pre_at <= target["user_label_at"])
    _annotate_status(target, workspace=workspace)
    class_id = str(target.get("class_id") or "")
    rows = [target if row.get("case_id") == case_id else row for row in rows]
    for cid in sorted({str(row.get("class_id") or "") for row in rows}):
        _write_cases(workspace, cid, [row for row in rows if str(row.get("class_id") or "") == cid])
    append_audit(workspace, "label_confirmed", {"case_id": case_id, "label": label,
                                                "source": source, "class_id": class_id})
    from partner.evolution import review_items

    if review_items.items_exist(workspace):
        append_audit(workspace, "review.item.labeled", {
            "item_id": target.get("item_id") or case_id, "check_id": class_id,
            "label": str(label), "actor": str(source), "source": str(source)})
    write_labels_manifest(workspace)
    return target


def apply_replay_result(workspace: str | Path, case_id: str, observed_entry: Mapping[str, Any], *,
                        unreplayable: bool = False, reason: str = "") -> dict[str, Any]:
    """Append/replace the current-version observed entry and persist the case."""

    rows = load_cases(workspace)
    target = next((row for row in rows if row.get("case_id") == case_id), None)
    if target is None:
        raise KeyError(f"unknown case: {case_id}")
    if unreplayable:
        target["unreplayable"] = True
        target["unreplayable_reason"] = str(reason or "snapshot not replayable")
        target["observed"] = list(target.get("observed") or [])
        _annotate_status(target, workspace=workspace)
    else:
        entry = dict(observed_entry)
        entry["at"] = entry.get("at") or now_iso()
        previous = [e for e in (target.get("observed") or []) if isinstance(e, Mapping)
                    and not (e.get("protocol_version") == entry.get("protocol_version")
                             and e.get("protocol_fingerprint") == entry.get("protocol_fingerprint")
                             and e.get("code_fingerprint") == entry.get("code_fingerprint"))]
        previous.append(entry)
        target["observed"] = previous
        target["unreplayable"] = False
        target.pop("unreplayable_reason", None)
        label = target.get("user_label")
        if label not in (None, "") and str(entry.get("value")) == str(label):
            target["ever_fixed"] = True
            target["fixed_at"] = now_iso()
        _annotate_status(target, workspace=workspace)
    class_id = str(target.get("class_id") or "")
    rows = [target if row.get("case_id") == case_id else row for row in rows]
    for cid in sorted({str(row.get("class_id") or "") for row in rows}):
        _write_cases(workspace, cid, [row for row in rows if str(row.get("class_id") or "") == cid])
    append_audit(workspace, "replay_observed", {"case_id": case_id, "class_id": class_id,
                                                "unreplayable": bool(unreplayable),
                                                "value": None if unreplayable else observed_entry.get("value"),
                                                "protocol_version": None if unreplayable else observed_entry.get("protocol_version")})
    from partner.evolution import review_items

    if review_items.items_exist(workspace):
        append_audit(workspace, "review.item.reval_done", {
            "item_id": target.get("item_id") or case_id, "check_id": class_id,
            "value": None if unreplayable else observed_entry.get("value"),
            "protocol_version": None if unreplayable else observed_entry.get("protocol_version"),
            "unreplayable": bool(unreplayable)})
    return target


# ---------------------------------------------------------------------------
# history scan / candidate selection / prelabel


def _iter_conversations(workspace: str | Path) -> list[dict[str, Any]]:
    folder = Path(workspace).expanduser() / "conversations"
    out: list[dict[str, Any]] = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("conv_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        data = read_json(path, {})
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            data["_path"] = str(path)
            out.append(data)
    return out


def _is_directish(assistant: Mapping[str, Any]) -> bool:
    extra = assistant.get("extra") if isinstance(assistant.get("extra"), Mapping) else {}
    kind = str(extra.get("kind") or "")
    if kind in {"cua", "evolution"}:
        return False
    return True


def _has_artifact(assistant: Mapping[str, Any]) -> bool:
    extra = assistant.get("extra") if isinstance(assistant.get("extra"), Mapping) else {}
    arts = extra.get("artifacts") or []
    return bool(arts)


def _reply_sentences(text: str) -> int:
    return len([part for part in re.split(r"[。！？!?.\n]+", str(text or "")) if part.strip()])


def classify_misattach_prelabel(user_msg: str, reply: str, artifacts: list[Any]) -> dict[str, Any]:
    """Pre-registered heuristic prelabel (never a user label)."""

    explicit = bool(_ATTACH_RE.search(user_msg or ""))
    boundary = bool(_BOUNDARY_RE.search(user_msg or "")) and not explicit
    if explicit:
        label, stratum, confidence = "attach", "clear_attach", "high"
    elif boundary:
        label, stratum, confidence = "no_attach", "boundary", "medium"
    else:
        label, stratum, confidence = "no_attach", "clear_no_attach", "high"
    return {"label": label, "confidence": confidence, "stratum": stratum,
            "model": "heuristic-v1", "at": now_iso(),
            "note": "prelabel only; not a user label. User confirms or corrects."}


def classify_brief_prelabel(user_msg: str, reply: str) -> dict[str, Any]:
    sentences = _reply_sentences(reply)
    length = len(str(reply or "").strip())
    if sentences <= 1 or length < 60:
        label, stratum, confidence = "brief", "clear_brief", "high"
    elif sentences == 2 or length < 110:
        label, stratum, confidence = "brief", "boundary", "medium"
    else:
        label, stratum, confidence = "adequate", "clear_adequate", "high"
    return {"label": label, "confidence": confidence, "stratum": stratum,
            "model": "heuristic-v1", "at": now_iso(),
            "note": "prelabel only; not a user label. User confirms or corrects."}


def _case_id(class_id: str, conversation_id: str, message_id: str) -> str:
    return f"case_{class_id}_{_sha256_text(conversation_id + '|' + message_id)[:10]}"


def _case_row(*, class_id: str, conversation_id: str, turn_id: str, message_id: str,
              user_msg: str, reply: str, artifacts: list[Any], prelabel: dict[str, Any],
              context_ref: str, signal_ids: list[str] | None = None,
              protocol: Mapping[str, Any] | None = None) -> dict[str, Any]:
    created = now_iso()
    snapshot = {
        "user_msg": _sanitize_text(user_msg, limit=400),
        "reply": _sanitize_text(reply, limit=400),
        "artifacts": _safe_list(artifacts),
        "context_ref": context_ref,
        "captured_at": created,
        "note": "sanitized snapshot for local review; full original stays at context_ref (not copied into evidence/report)",
    }
    return {
        "case_id": _case_id(class_id, conversation_id, message_id),
        "class_id": class_id,
        "turn_id": turn_id,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "user_msg": snapshot["user_msg"],
        "context_ref": context_ref,
        "reply": snapshot["reply"],
        "artifacts": snapshot["artifacts"],
        "user_label": None,
        "agent_prelabel": prelabel,
        "observed": [],
        "status": "pending_label",
        "snapshot": snapshot,
        "signal_ids": list(signal_ids or []),
        "protocol_version_at_capture": int((protocol or {}).get("protocol_version", 0)),
        "created_at": created,
        "updated_at": created,
        "ever_fixed": False,
    }


def scan_signals(workspace: str | Path) -> dict[str, int]:
    """Detect correction/reask/dissatisfaction signals in history and store once."""

    seen: set[str] = set()
    for row in user_signals.list_interaction_signals(workspace, limit=5000):
        meta = row.get("metadata") if isinstance(row.get("metadata"), Mapping) else {}
        seen.add(f"{meta.get('conversation_id','')}|{meta.get('message_id','')}|{meta.get('signal_type','')}")
    counts = {"correction": 0, "reask": 0, "dissatisfaction": 0, "silence": 0, "thumbs_down": 0, "recorded": 0}
    for conv in _iter_conversations(workspace):
        cid = str(conv.get("conversation_id") or Path(conv.get("_path", "")).stem)
        msgs = conv.get("messages") or []
        for index, msg in enumerate(msgs):
            if msg.get("role") != "user":
                continue
            text = str(msg.get("text") or "")
            signal_type = ""
            if _CORRECTION_RE.search(text):
                signal_type = "correction"
            elif _REASK_RE.search(text):
                signal_type = "reask"
            elif _DISSAT_RE.search(text):
                signal_type = "dissatisfaction"
            if not signal_type:
                continue
            mid = str(msg.get("message_id") or index)
            key = f"{cid}|{mid}|{signal_type}"
            if key in seen:
                counts[signal_type] += 1
                continue
            result = user_signals.record_interaction_signal(
                workspace, signal_type, text, conversation_id=cid, message_id=mid,
                review_class="misattached_artifact" if signal_type == "dissatisfaction" else "",
                source="review_scan", metadata={"scan": "history"})
            if result.get("ok"):
                counts[signal_type] += 1
                counts["recorded"] += 1
                seen.add(key)
    return counts


def scan_history(workspace: str | Path, *, limit_per_class: int = 60,
                 holdout_ratio: float = 0.2, reseed_holdout: bool = False) -> dict[str, Any]:
    """Build candidate case sets from historical Q&A; keep existing user labels."""

    protocol = protocol_info(workspace)
    existing = {row.get("case_id"): row for row in load_cases(workspace)}
    existing_holdout = {row.get("case_id"): row for row in load_holdout(workspace)}
    locked_holdout = {cid for cid, row in existing_holdout.items()
                      if row.get("user_label") not in (None, "")}
    signal_counts = scan_signals(workspace)
    candidates: dict[str, list[dict[str, Any]]] = {cid: [] for cid in CLASS_BY_ID}
    signal_rows = user_signals.list_interaction_signals(workspace, limit=5000)
    by_conv_msg: dict[tuple[str, str], list[str]] = {}
    by_conv: dict[str, list[str]] = {}
    for row in signal_rows:
        meta = row.get("metadata") if isinstance(row.get("metadata"), Mapping) else {}
        key = (str(meta.get("conversation_id") or ""), str(meta.get("message_id") or ""))
        by_conv_msg.setdefault(key, []).append(str(row.get("id") or ""))
        if meta.get("conversation_id"):
            by_conv.setdefault(str(meta["conversation_id"]), []).append(str(row.get("id") or ""))

    for conv in _iter_conversations(workspace):
        cid = str(conv.get("conversation_id") or Path(conv.get("_path", "")).stem)
        msgs = conv.get("messages") or []
        for index, msg in enumerate(msgs):
            if msg.get("role") != "assistant" or not _is_directish(msg):
                continue
            user = msgs[index - 1] if index > 0 and msgs[index - 1].get("role") == "user" else None
            if user is None:
                continue
            user_text = str(user.get("text") or "")
            reply_text = str(msg.get("text") or "")
            extra = msg.get("extra") if isinstance(msg.get("extra"), Mapping) else {}
            artifacts = extra.get("artifacts") if isinstance(extra.get("artifacts"), list) else []
            mid = str(msg.get("message_id") or f"m{index}")
            turn_id = str(msg.get("message_id") or f"turn_{index}")
            context_ref = f"conversation:{cid}#message:{mid}"
            sig_ids = sorted(set(
                by_conv_msg.get((cid, str(user.get("message_id") or "")), [])
                + by_conv_msg.get((cid, mid), [])
                + by_conv.get(cid, [])))
            if not user_text.strip() or not reply_text.strip():
                continue
            # misattached_artifact: any direct-ish Q&A (prelabel attach/no_attach)
            pre = classify_misattach_prelabel(user_text, reply_text, artifacts)
            row = _case_row(class_id="misattached_artifact", conversation_id=cid, turn_id=turn_id,
                            message_id=mid, user_msg=user_text, reply=reply_text,
                            artifacts=artifacts, prelabel=pre, context_ref=context_ref,
                            signal_ids=sig_ids, protocol=protocol)
            candidates["misattached_artifact"].append(row)
            # too_brief_reply: question-like turns (not explicit artifact request)
            if not _ATTACH_RE.search(user_text):
                pre2 = classify_brief_prelabel(user_text, reply_text)
                row2 = _case_row(class_id="too_brief_reply", conversation_id=cid, turn_id=turn_id,
                                 message_id=mid, user_msg=user_text, reply=reply_text,
                                 artifacts=artifacts, prelabel=pre2, context_ref=context_ref,
                                 signal_ids=sig_ids, protocol=protocol)
                candidates["too_brief_reply"].append(row2)

    summary: dict[str, Any] = {"scanned_at": now_iso(), "signal_counts": signal_counts, "classes": {}}
    case_counts: dict[str, int] = {}
    for cid, rows in candidates.items():
        # dedupe deterministic + newest first, stratified preserve boundary
        dedup: dict[str, dict[str, Any]] = {}
        for row in rows:
            dedup.setdefault(row["case_id"], row)
        ordered = list(dedup.values())
        # stratified selection: existing user-labelled cases first (history never dropped),
        # then signal-linked (traceability), then boundary, then clear, capped.
        known = {**existing, **existing_holdout}
        labelled = [r for r in ordered if (known.get(r["case_id"]) or {}).get("user_label") not in (None, "")]
        rest = [r for r in ordered if r not in labelled]
        linked = [r for r in rest if r.get("signal_ids")]
        boundaries = [r for r in rest if r not in linked and r["agent_prelabel"]["stratum"] == "boundary"]
        clears = [r for r in rest if r not in linked and r["agent_prelabel"]["stratum"] != "boundary"]
        selected = []
        for row in labelled + linked + boundaries[: max(1, limit_per_class // 4)] + clears:
            if row["case_id"] not in {x["case_id"] for x in selected}:
                selected.append(row)
            if len(selected) >= limit_per_class:
                break
        # keep existing labels/observed if case already existed
        merged: list[dict[str, Any]] = []
        for row in selected:
            old = existing.get(row["case_id"]) or existing_holdout.get(row["case_id"])
            if old:
                row["user_label"] = old.get("user_label")
                row["user_label_at"] = old.get("user_label_at", "")
                row["label_source"] = old.get("label_source", "")
                row["observed"] = list(old.get("observed") or [])
                row["ever_fixed"] = bool(old.get("ever_fixed"))
                row["unreplayable"] = bool(old.get("unreplayable"))
                row["status"] = old.get("status") or "pending_label"
            if row["user_label"] not in (None, ""):
                _annotate_status(row, workspace=workspace)
            merged.append(row)
        # deterministic holdout split (every 5th) unless existing holdout case
        holdout_rows: list[dict[str, Any]] = []
        main_rows: list[dict[str, Any]] = []
        for index, row in enumerate(merged):
            in_holdout = row["case_id"] in locked_holdout or (index % 5 == 4 and not reseed_holdout)
            (holdout_rows if in_holdout else main_rows).append(row)
        if not holdout_rows and len(main_rows) >= 5:
            holdout_rows = [main_rows.pop(len(main_rows) // 2)]
        _write_cases(workspace, cid, main_rows, holdout=False)
        _write_cases(workspace, cid, holdout_rows, holdout=True)
        case_counts[cid] = len(main_rows)
        summary["classes"][cid] = {"total_candidates": len(ordered), "main": len(main_rows),
                                   "holdout": len(holdout_rows),
                                   "prelabel_strata": {s: sum(1 for r in main_rows if r["agent_prelabel"]["stratum"] == s)
                                                       for s in ("clear_attach", "clear_no_attach", "clear_brief", "clear_adequate", "boundary")}}
    # classes ordering uses main candidates; include classes with zero cases too
    classes = build_classes(workspace, case_counts=case_counts, signal_counts=signal_counts)
    summary["classes_ranked"] = [{"class_id": r["class_id"], "priority": r["priority"],
                                  "candidate_cases": r["candidate_cases"]} for r in classes["classes"]]
    append_audit(workspace, "history_scan", {"signal_counts": signal_counts, "case_counts": case_counts})
    write_labels_manifest(workspace, by="scan_history")
    return summary


def export_jsonl(workspace: str | Path, *, class_id: str | None = None) -> str:
    rows = load_cases(workspace, class_id=class_id)
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


def overview(workspace: str | Path, *, tab: str = "pending_label", class_id: str | None = None) -> dict[str, Any]:
    protocol = protocol_info(workspace)
    rows = load_cases(workspace, class_id=class_id)
    for row in rows:
        _annotate_status(row, workspace=workspace)
    counts: dict[str, int] = {state: 0 for state in CASE_STATUSES}
    for row in rows:
        counts[str(row.get("status") or "pending_label")] = counts.get(str(row.get("status") or "pending_label"), 0) + 1
    selected = rows if tab in {"all", "全部历史", "all_history"} else [r for r in rows if r.get("status") == tab]
    selected.sort(key=lambda r: (0 if r.get("status") == "regressed" else 1, r.get("status") != "pending_label", str(r.get("case_id"))))
    classes = load_classes(workspace)
    loop_state = read_json(review_root(workspace) / "loop_state.json", {}) or {}
    return {
        "selected_classes": list(loop_state.get("selected_classes") or []),
        "protocol": {k: protocol[k] for k in ("protocol_version", "approved_rules", "active_rules", "rules_dir", "protocol_fingerprint")},
        "last_reviewed_at": read_json(review_root(workspace) / "last_review.json", {}).get("last_reviewed_at", ""),
        "tabs": {
            "pending_label": counts.get("pending_label", 0),
            "open": counts.get("open", 0),
            "fixed": counts.get("fixed", 0),
            "regressed": counts.get("regressed", 0),
            "needs_review": counts.get("needs_review", 0),
            "unreplayable": counts.get("unreplayable", 0),
            "all": len(rows),
        },
        "counts": counts,
        "classes": classes,
        "cases": selected,
        "config": load_config(workspace),
        "holdout_exposed": False,
        "prelabel_disclaimer": "agent_prelabel 仅用于冒烟/排序，不是用户标签；user_label 只能由用户确认。",
        "status_machine": list(CASE_STATUSES),
    }


__all__ = [
    "CASE_FIELDS", "CASE_STATUSES", "CLASS_DEFS", "CLASS_BY_ID", "DEFAULT_CONFIG",
    "REVIEW_REL", "append_audit", "apply_replay_result", "build_classes", "cases_hash",
    "classify_brief_prelabel", "classify_misattach_prelabel", "confirmed_labels",
    "current_observed_fingerprint", "ensure_config", "export_jsonl", "label_case",
    "load_cases", "load_classes", "load_config", "load_holdout", "now_iso", "overview",
    "protocol_info", "review_root", "scan_history", "scan_signals", "status_for",
    "verify_audit_chain", "write_labels_manifest",
]
