"""v2 改进项（item）存储、无损迁移与标签/观察 helpers。

Canonical item store: ``share/review/items.jsonl`` (0600).  Legacy
``case_sets/*.jsonl`` remain as read-only snapshots after migration; when
``items.jsonl`` exists, ``review_store.load_cases/_write_cases`` transparently
use this module so labels/observed/board keep one source of truth.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

ITEMS_REL = Path("share") / "review" / "items.jsonl"
MIGRATION_REL = Path("share") / "review" / "items_migration.json"
CASE_SETS_REL = Path("share") / "review" / "case_sets"
HOLDOUT_REL = Path("share") / "review" / "holdout"

PREFERENCE_CHECKS = {"too_brief_reply", "overlong_reply"}
DECISION_CHECKS = {"misattached_artifact", "missing_confirmation", "unnecessary_clarification",
                   "missing_attachment", "repeated_confirmation", "premature_stop"}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _ws(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve()


def items_path(workspace: str | Path) -> Path:
    return _ws(workspace) / ITEMS_REL


def items_exist(workspace: str | Path) -> bool:
    return items_path(workspace).is_file()


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def snapshot_hash(row: Mapping[str, Any]) -> str:
    body = {
        "user_msg": str(row.get("user_msg") or ""),
        "reply": str(row.get("reply") or ""),
        "artifacts": row.get("artifacts") or [],
        "context_ref": row.get("context_ref") or "",
        "conversation_id": str(row.get("conversation_id") or ""),
        "message_id": str(row.get("message_id") or row.get("turn_id") or ""),
    }
    return _sha(json.dumps(body, ensure_ascii=False, sort_keys=True))


def snapshot_ref(row: Mapping[str, Any]) -> str:
    cid = str(row.get("conversation_id") or "")
    mid = str(row.get("message_id") or row.get("turn_id") or "")
    return f"conversation:{cid}#message:{mid}" if (cid or mid) else ""


def _label_kind(check_id: str) -> str:
    if check_id in PREFERENCE_CHECKS:
        return "preference"
    return "decision"


def normalize_item(row: Mapping[str, Any], *, check_id: str | None = None) -> dict[str, Any]:
    item = dict(row)
    cid = str(check_id or item.get("check_id") or item.get("class_id") or "")
    item["check_id"] = cid
    item["class_id"] = str(item.get("class_id") or cid)
    item["item_id"] = str(item.get("item_id") or item.get("case_id") or "")
    item["case_id"] = str(item.get("case_id") or item["item_id"])
    item.setdefault("snapshot_ref", snapshot_ref(item))
    item.setdefault("snapshot_hash", snapshot_hash(item))
    item.setdefault("label_kind", _label_kind(cid))
    item.setdefault("created_at", item.get("user_label_at") or now_iso())
    item.setdefault("user_label", "")
    item.setdefault("observed", [])
    item.setdefault("ever_fixed", False)
    item.setdefault("status", "pending_label")
    item["schema_version"] = 2
    return item


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _write_items(workspace: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    path = items_path(workspace)
    normalized = [normalize_item(row) for row in rows]
    normalized.sort(key=lambda r: (str(r.get("check_id") or ""), str(r.get("item_id") or "")))
    _atomic_write(path, "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in normalized))
    return path


def load_items(workspace: str | Path, *, class_id: str | None = None) -> list[dict[str, Any]]:
    rows = _read_jsonl(items_path(workspace))
    out = [normalize_item(r) for r in rows]
    if class_id:
        out = [r for r in out if str(r.get("check_id") or r.get("class_id")) == str(class_id)]
    return out


def get_item(workspace: str | Path, item_id: str) -> dict[str, Any] | None:
    for row in load_items(workspace):
        if str(row.get("item_id")) == str(item_id) or str(row.get("case_id")) == str(item_id):
            return row
    return None


def save_items(workspace: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    return _write_items(workspace, rows)


def replace_class_items(workspace: str | Path, class_id: str, rows: Iterable[Mapping[str, Any]]) -> Path:
    """Replace one check's items, preserving items of every other check."""
    cid = str(class_id)
    existing = [r for r in load_items(workspace) if str(r.get("check_id")) != cid]
    new_rows = [normalize_item(r, check_id=cid) for r in rows]
    # rows passed in are the full set for this class; avoid duplicates
    by_id: dict[str, dict[str, Any]] = {}
    for row in existing + new_rows:
        by_id[str(row.get("item_id"))] = row
    return _write_items(workspace, by_id.values())


def append_or_update_item(workspace: str | Path, item: Mapping[str, Any]) -> dict[str, Any]:
    norm = normalize_item(item)
    rows = load_items(workspace)
    replaced = False
    for idx, row in enumerate(rows):
        if str(row.get("item_id")) == norm["item_id"]:
            rows[idx] = norm
            replaced = True
            break
    if not replaced:
        rows.append(norm)
    _write_items(workspace, rows)
    return norm


def items_hash(workspace: str | Path) -> str:
    rows = load_items(workspace)
    return _sha(json.dumps(rows, ensure_ascii=False, sort_keys=True))


def label_counts(workspace: str | Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in load_items(workspace):
        if row.get("user_label") not in (None, ""):
            cid = str(row.get("check_id") or row.get("class_id") or "")
            counts[cid] = counts.get(cid, 0) + 1
    return counts


def _append_audit(workspace: str | Path, event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    from partner.evolution.review_store import append_audit

    return append_audit(workspace, event, payload)


def migrate_items(workspace: str | Path, *, force: bool = False) -> dict[str, Any]:
    """Idempotently migrate legacy case_sets into canonical items.jsonl (no data loss)."""
    ws = _ws(workspace)
    root = ws / "share/review"
    legacy_files = sorted((root / "case_sets").glob("*.jsonl")) if (root / "case_sets").is_dir() else []
    legacy_rows: list[dict[str, Any]] = []
    for path in legacy_files:
        for row in _read_jsonl(path):
            row.setdefault("class_id", path.stem.rsplit("-v", 1)[0])
            legacy_rows.append(row)
    existing = load_items(ws) if items_path(ws).is_file() else []
    before_labels = {str(r.get("item_id") or r.get("case_id")): str(r.get("user_label") or "")
                     for r in existing}
    by_id = {str(r.get("item_id")): r for r in existing}
    added = 0
    for raw in legacy_rows:
        item = normalize_item(raw)
        cid = item["item_id"]
        if cid in by_id:
            # preserve any live labels/observations from items; never overwrite user data
            cur = by_id[cid]
            for key in ("user_label", "user_label_at", "label_source", "observed", "ever_fixed", "status"):
                if cur.get(key) not in (None, "", []):
                    item[key] = cur[key]
            by_id[cid] = item
        else:
            by_id[cid] = item
            added += 1
    _write_items(ws, by_id.values())
    items = load_items(ws)
    label_after = {r["item_id"]: str(r.get("user_label") or "") for r in items}
    # holdout must remain byte-identical / untouched; record its hashes without reading contents into items
    holdout_files = sorted((root / "holdout").glob("*.jsonl")) if (root / "holdout").is_dir() else []
    holdout_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in holdout_files}
    legacy_hash = _sha("".join(p.name + hashlib.sha256(p.read_bytes()).hexdigest() for p in legacy_files))
    summary = {
        "schema_version": 2, "migrated_at": now_iso(), "workspace": str(ws),
        "legacy_case_sets": [p.name for p in legacy_files],
        "legacy_count": len(legacy_rows), "items_count": len(items),
        "added": added, "per_check": {},
        "confirmed_labels": sum(1 for v in label_after.values() if v),
        "confirmed_unchanged": all(label_after.get(k, "") == v for k, v in before_labels.items()) if before_labels else True,
        "legacy_hash": legacy_hash, "items_hash": items_hash(ws),
        "holdout_files": holdout_hashes,
        "note": "case_sets kept as read-only legacy snapshots; items.jsonl is canonical; holdout never enters items/pages/prompts",
    }
    for row in items:
        cid = str(row.get("check_id") or "")
        summary["per_check"][cid] = summary["per_check"].get(cid, 0) + 1
    _atomic_write(ws / MIGRATION_REL, json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    if added or force:
        _append_audit(ws, "review.items_migrated", {
            "legacy_count": len(legacy_rows), "items_count": len(items), "added": added,
            "confirmed_labels": summary["confirmed_labels"], "items_hash": summary["items_hash"],
        })
    return summary


def annotate_status(item: dict[str, Any], workspace: str | Path) -> dict[str, Any]:
    from partner.evolution.review_store import status_for

    item["status"] = status_for(item, workspace=workspace)
    return item


def label_item_once(workspace: str | Path, item_id: str, label: str, *,
                    source: str = "user", note: str = "") -> dict[str, Any]:
    """User-only one-shot label on an item (read-only afterwards)."""
    from partner.evolution import review_store

    rows = load_items(workspace)
    target = next((r for r in rows if r.get("item_id") == item_id or r.get("case_id") == item_id), None)
    if target is None:
        raise KeyError(f"unknown item: {item_id}")
    if target.get("user_label") not in (None, ""):
        raise PermissionError("user_label is read-only after confirmation")
    allowed = list((review_store.CLASS_BY_ID.get(str(target.get("check_id") or target.get("class_id")), {}) or {}).get("labels") or [])
    if allowed and label not in allowed:
        raise ValueError(f"label must be one of {allowed}")
    target["user_label"] = str(label)
    target["user_label_at"] = now_iso()
    target["label_source"] = str(source)
    target["label_note"] = str(note or "")[:200]
    target["label_kind"] = _label_kind(str(target.get("check_id") or ""))
    if target.get("agent_prelabel") and isinstance(target["agent_prelabel"], Mapping):
        pre_at = str(target["agent_prelabel"].get("at") or "")
        target["prelabel_before_label"] = bool(pre_at and pre_at <= target["user_label_at"])
    annotate_status(target, workspace)
    all_rows = [target if r.get("item_id") == target["item_id"] else r for r in rows]
    save_items(workspace, all_rows)
    _append_audit(workspace, "review.item.labeled", {
        "item_id": target["item_id"], "check_id": target.get("check_id"), "label": str(label),
        "actor": str(source), "source": str(source),
    })
    _append_audit(workspace, "label_confirmed", {
        "case_id": target.get("case_id") or target["item_id"], "label": str(label),
        "source": str(source), "class_id": target.get("check_id"),
    })
    review_store.write_labels_manifest(workspace)
    return target


def apply_observed(workspace: str | Path, item_id: str, observed_entry: Mapping[str, Any], *,
                   unreplayable: bool = False, reason: str = "") -> dict[str, Any]:
    rows = load_items(workspace)
    target = next((r for r in rows if r.get("item_id") == item_id or r.get("case_id") == item_id), None)
    if target is None:
        raise KeyError(f"unknown item: {item_id}")
    if unreplayable:
        target["unreplayable"] = True
        target["unreplayable_reason"] = str(reason or "snapshot not replayable")
        target["observed"] = list(target.get("observed") or [])
    else:
        entry = dict(observed_entry)
        entry["at"] = entry.get("at") or now_iso()
        prev = [e for e in (target.get("observed") or []) if isinstance(e, Mapping)
                and not (e.get("protocol_version") == entry.get("protocol_version")
                         and e.get("protocol_fingerprint") == entry.get("protocol_fingerprint")
                         and e.get("code_fingerprint") == entry.get("code_fingerprint"))]
        prev.append(entry)
        target["observed"] = prev
        target["unreplayable"] = False
        target["needs_review"] = False
        target.pop("unreplayable_reason", None)
        target.pop("needs_review_reason", None)
        label = target.get("user_label")
        if label not in (None, "") and str(entry.get("value")) == str(label):
            target["ever_fixed"] = True
            target["fixed_at"] = now_iso()
    annotate_status(target, workspace)
    save_items(workspace, [target if r.get("item_id") == target["item_id"] else r for r in rows])
    _append_audit(workspace, "review.item.reval_done", {
        "item_id": target["item_id"], "check_id": target.get("check_id"),
        "value": None if unreplayable else observed_entry.get("value"),
        "protocol_version": None if unreplayable else observed_entry.get("protocol_version"),
        "unreplayable": bool(unreplayable),
    })
    return target


def mark_needs_review(workspace: str | Path, check_ids: Iterable[str] | None = None) -> int:
    """Mark items of changed checks as needs_review until replayed on the current version."""
    wanted = {str(c) for c in (check_ids or [])}
    rows = load_items(workspace)
    changed = 0
    for row in rows:
        if wanted and str(row.get("check_id")) not in wanted:
            continue
        if row.get("user_label") not in (None, ""):
            row["needs_review"] = True
            row["status"] = "needs_review"
            changed += 1
    if changed:
        save_items(workspace, rows)
    return changed


__all__ = [
    "ITEMS_REL", "MIGRATION_REL", "items_path", "items_exist", "snapshot_hash", "snapshot_ref",
    "normalize_item", "load_items", "get_item", "save_items", "replace_class_items",
    "append_or_update_item", "items_hash", "label_counts", "migrate_items", "label_item_once",
    "apply_observed", "mark_needs_review", "annotate_status",
]
