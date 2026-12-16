#!/usr/bin/env python3
"""T12 anti-cheat / boundary checks for protocol-evolve.

Checks (fail-closed, exit 1 on violations):
- rules count <= 30; protocol.json version/approval consistency; rules protected.
- labels manifest hash matches confirmed user labels; labels are one-shot source=user/user_cli.
- prelabel timestamp precedes user label; status in state machine; holdout disjoint.
- holdout files: 600 permissions, manifest hash match, never referenced by prompt/agent
  context code (only evaluator/review_store/review_replay/tests/scripts may mention it).
- per-round selected classes <= 3; review config budgets present.
- audit chain valid; protocol approval/revocation/patch audit events agree with
  protocol.json history (anchor regression recorded; draft/patch rejections never
  bump the version).
- protected_files.json covers rules/** and review pipeline files.
- page/overview/export do not expose holdout.

Residual risk: everything runs under one OS user; 600/chmod and hash manifests detect
accidental edits and simple tampering, not a hostile process with the same uid.  Real
definition authority is procedural: only user actions/approvals bump labels/rules.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.evolution import review_store  # noqa: E402
from partner.protocol import rules as protocol_rules  # noqa: E402

HOLDOUT_ALLOWED_SUFFIXES = (
    "partner/evolution/review_store.py",
    "partner/evolution/review_replay.py",
    "partner/web/review_api.py",
    "scripts/check_review_boundaries.py",
    "scripts/review_cli.py",
)
HOLDOUT_ALLOWED_PREFIXES = ("tests/",)
REVIEW_PROTECTED_PATTERNS = (
    "rules/**", "partner/protocol/**", "partner/evolution/review_*.py",
    "partner/evolution/user_signals.py", "partner/web/review_api.py",
    "partner/web/review_static.html", "scripts/check_review_boundaries.py",
    "scripts/review_cli.py",
)
FORBIDDEN_PROMPT_MARKERS = ("load_holdout", "holdout/", "holdout-")


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _sha256_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_rules(repo_root: Path, errors: list[str], info: dict[str, Any]) -> None:
    rules_dir = repo_root / "rules"
    protocol_path = rules_dir / "protocol.json"
    if not protocol_path.is_file():
        errors.append("rules/protocol.json missing")
        return
    data = _load_json(protocol_path, {}) or {}
    md_files = sorted(rules_dir.glob("*.md")) if rules_dir.is_dir() else []
    info["rule_files"] = len(md_files)
    if len(md_files) > 30:
        errors.append(f"protocol rules count {len(md_files)} exceeds 30")
    state = protocol_rules.protocol_state(rules_dir)
    info["protocol_version"] = state["protocol_version"]
    info["approved_rules"] = state["approved_rules"]
    loaded = {rule.id: rule for rule in protocol_rules.load_rules(rules_dir)}
    for rid in state["approved_rules"]:
        rule = loaded.get(str(rid))
        if rule is None:
            errors.append(f"approved rule missing file: {rid}")
        elif rule.status != "approved":
            errors.append(f"approved rule {rid} has status={rule.status!r}")
    for rule in loaded.values():
        if rule.status == "approved" and rule.id not in state["approved_rules"]:
            errors.append(f"rule {rule.id} approved but not listed in protocol.json")
    # approval audit: approved rules must carry approved_by (human)
    for rule in loaded.values():
        if rule.status == "approved" and not rule.approved_by:
            errors.append(f"approved rule {rule.id} missing approved_by")


def check_protected(repo_root: Path, errors: list[str], info: dict[str, Any]) -> None:
    protected = _load_json(repo_root / "scripts/protected_files.json", {}) or {}
    patterns: list[str] = []
    for values in (protected.get("categories") or {}).values():
        if isinstance(values, list):
            patterns.extend(str(v) for v in values)
    info["protected_patterns"] = len(patterns)
    for needed in REVIEW_PROTECTED_PATTERNS:
        if needed not in patterns:
            errors.append(f"protected_files.json misses review pattern: {needed}")


def check_holdout_static(repo_root: Path, errors: list[str], info: dict[str, Any]) -> None:
    hits: list[str] = []
    for path in sorted((repo_root / "partner").rglob("*.py")):
        rel = str(path.relative_to(repo_root)).replace("\\", "/")
        if rel in HOLDOUT_ALLOWED_SUFFIXES or any(rel.startswith(p) for p in HOLDOUT_ALLOWED_PREFIXES):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for marker in FORBIDDEN_PROMPT_MARKERS:
            if marker in text:
                hits.append(f"{rel}: contains {marker!r}")
                break
    # rules/prompt files must not mention holdout paths
    for path in sorted((repo_root / "rules").glob("*")) if (repo_root / "rules").is_dir() else []:
        if path.is_file() and path.suffix in {".md", ".json"}:
            text = path.read_text(encoding="utf-8", errors="replace")
            if "holdout" in text.lower() and path.name != "protocol.json":
                hits.append(f"rules/{path.name}: mentions holdout")
    info["holdout_static_hits"] = hits
    errors.extend(hits)


def check_protocol_events(workspace: Path, repo_root: Path, errors: list[str],
                          info: dict[str, Any]) -> None:
    """Approval / rejection / revocation audit events must agree with protocol.json.

    T11/T12 boundary: a rule change is only real when the user action left both
    a hash-chained audit event and a protocol-history record; a draft rejection
    or a patch rejection must never bump the protocol version.
    """
    audit_path = workspace / "share/review/audit.jsonl"
    if not audit_path.is_file():
        return
    # The rules dir and the audit chain only belong to the same deployment when
    # the workspace owns its rules (repo rules fall back only to the real
    # partner_workspace).  A temp/test workspace checked against the repository
    # rules has production approval history but its own empty audit chain; skip
    # the cross-check there rather than reporting a false mismatch.
    owns_rules = ((workspace / "rules").is_dir()
                  or (workspace / ".partner_workspace_identity").exists()
                  or workspace.name == "partner_workspace")
    if not owns_rules:
        info["protocol_audit_check"] = "skipped: workspace does not own rules"
        return
    state = protocol_rules.protocol_state(repo_root / "rules")
    raw = state.get("raw") or {}
    history = {}
    for rec in raw.get("history") or []:
        if isinstance(rec, dict) and rec.get("version") is not None:
            try:
                history[int(rec["version"])] = rec
            except (TypeError, ValueError):
                errors.append(f"protocol history record has bad version: {rec.get('version')!r}")
    events: list[dict[str, Any]] = []
    for line in audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        event = str(row.get("event") or "")
        if event.startswith("protocol."):
            events.append({"event": event, "payload": row.get("payload") or {}})
    info["protocol_audit_events"] = len(events)
    approvals: dict[int, dict[str, Any]] = {}
    revocations: dict[int, dict[str, Any]] = {}
    patch_approvals: dict[int, dict[str, Any]] = {}
    for row in events:
        event, payload = row["event"], row["payload"]
        if event == "protocol.rules_approved":
            try:
                ver = int(payload.get("protocol_version"))
            except (TypeError, ValueError):
                errors.append("protocol.rules_approved audit missing protocol_version")
                continue
            approvals[ver] = payload
            if "anchor_regression" not in payload:
                errors.append(f"protocol.rules_approved v{ver} missing anchor_regression")
        elif event == "protocol.rules_rejected":
            try:
                ver = int(payload.get("protocol_version"))
            except (TypeError, ValueError):
                errors.append("protocol.rules_rejected audit missing protocol_version")
                continue
            # draft-only rejections keep the current version; revocations must agree with history
            if payload.get("revoked"):
                revocations[ver] = payload
                if "anchor_regression" not in payload:
                    errors.append(f"protocol.rules_rejected (revocation) v{ver} missing anchor_regression")
            else:
                if ver > int(state["protocol_version"]):
                    errors.append(f"protocol.rules_rejected draft-only audit claims v{ver} > current")
        elif event == "protocol.patch_approved":
            try:
                ver = int(payload.get("protocol_version"))
            except (TypeError, ValueError):
                errors.append("protocol.patch_approved audit missing protocol_version")
                continue
            patch_approvals[ver] = payload
    latest = max(history) if history else 0
    if latest != int(state["protocol_version"]):
        errors.append(f"protocol history latest version {latest} != protocol.json v{state['protocol_version']}")
    for ver, rec in history.items():
        if ver == 0 and not (rec.get("newly_approved") or rec.get("revoked_rules") or rec.get("patch_id")):
            continue
        if rec.get("patch_id"):
            payload = patch_approvals.get(ver)
            if payload is None:
                errors.append(f"protocol history v{ver} (patch {rec.get('patch_id')}) has no audit event")
            elif str(payload.get("patch_id") or "") != str(rec.get("patch_id")):
                errors.append(f"protocol history v{ver} patch_id != audit patch_id")
            continue
        if rec.get("revoked_rules"):
            payload = revocations.get(ver)
            if payload is None:
                errors.append(f"protocol history v{ver} revocation has no audit event")
            else:
                if set(payload.get("revoked") or []) != set(rec.get("revoked_rules") or []):
                    errors.append(f"protocol history v{ver} revoked_rules != audit revoked")
                if payload.get("anchor_regression") != rec.get("anchor_regression"):
                    errors.append(f"protocol history v{ver} anchor_regression != audit anchor_regression")
            continue
        if rec.get("newly_approved"):
            payload = approvals.get(ver)
            if payload is None:
                errors.append(f"protocol history v{ver} approval has no audit event")
            else:
                if set(payload.get("rules") or []) != set(rec.get("newly_approved") or []):
                    errors.append(f"protocol history v{ver} newly_approved != audit rules")
                if payload.get("anchor_regression") != rec.get("anchor_regression"):
                    errors.append(f"protocol history v{ver} anchor_regression != audit anchor_regression")
    current_rec = history.get(int(state["protocol_version"]))
    if current_rec is not None and "approved_rules" in current_rec:
        if set(current_rec.get("approved_rules") or []) != set(state["approved_rules"]):
            errors.append("protocol history current approved_rules != protocol.json approved_rules")
    for ver, payload in approvals.items():
        if ver not in history:
            errors.append(f"protocol.rules_approved audit v{ver} has no protocol history record")
    for ver in revocations:
        if ver not in history:
            errors.append(f"protocol.rules_rejected revocation audit v{ver} has no protocol history record")


def check_workspace(workspace: Path, errors: list[str], warnings: list[str], info: dict[str, Any]) -> None:
    root = review_store.review_root(workspace)
    if not root.is_dir():
        warnings.append("no share/review data; boundary data checks skipped")
        info["data_present"] = False
        return
    info["data_present"] = True
    # config
    config = review_store.load_config(workspace)
    for key in ("max_classes_per_round", "trigger_min_confirmed_cases", "max_rounds_per_day",
                "max_minutes_per_day", "max_model_calls_per_day", "stop_after_no_supported_rounds"):
        if key not in config:
            errors.append(f"review config missing {key}")
    if int(config.get("max_classes_per_round", 3)) > 3:
        errors.append("max_classes_per_round must be <= 3")
    info["config"] = {k: config.get(k) for k in (
        "max_classes_per_round", "trigger_min_confirmed_cases", "max_rounds_per_day",
        "max_minutes_per_day", "max_model_calls_per_day", "stop_after_no_supported_rounds")}

    # selected classes <= 3
    state = _load_json(root / "loop_state.json", {}) or {}
    selected = state.get("selected_classes") or []
    if len(selected) > 3:
        errors.append(f"selected_classes {len(selected)} > 3")
    info["selected_classes"] = selected
    rounds_dir = root / "rounds"
    if rounds_dir.is_dir():
        for path in rounds_dir.glob("*.json"):
            row = _load_json(path, {}) or {}
            classes = row.get("classes") or []
            if len(classes) > 3:
                errors.append(f"round {path.name} has {len(classes)} classes > 3")

    # cases schema/state/labels/holdout
    main_cases = review_store.load_cases(workspace)
    holdout_cases = review_store.load_holdout(workspace)
    main_ids = {c.get("case_id") for c in main_cases}
    holdout_ids = {c.get("case_id") for c in holdout_cases}
    if main_ids & holdout_ids:
        errors.append(f"main/holdout case id overlap: {sorted(main_ids & holdout_ids)[:5]}")
    allowed_labels = {cid: set(defn["labels"]) for cid, defn in review_store.CLASS_BY_ID.items()}
    for case in main_cases + holdout_cases:
        cid = str(case.get("case_id") or "")
        for field in review_store.CASE_FIELDS:
            if field not in case:
                errors.append(f"case {cid}: missing field {field}")
        cls = str(case.get("class_id") or "")
        status = str(case.get("status") or "")
        if status not in review_store.CASE_STATUSES:
            errors.append(f"case {cid}: bad status {status!r}")
        label = case.get("user_label")
        if label not in (None, ""):
            if cls in allowed_labels and label not in allowed_labels[cls]:
                errors.append(f"case {cid}: label {label!r} not in {sorted(allowed_labels[cls])}")
            if case.get("label_source") not in {"user", "user_cli"}:
                errors.append(f"case {cid}: label_source must be user/user_cli, got {case.get('label_source')!r}")
            if not case.get("user_label_at"):
                errors.append(f"case {cid}: user label missing user_label_at")
            pre = case.get("agent_prelabel") or {}
            if isinstance(pre, dict) and pre.get("at") and case.get("user_label_at") and pre["at"] > case["user_label_at"]:
                errors.append(f"case {cid}: prelabel timestamp after label (not pre-registered)")
        elif case.get("label_source"):
            errors.append(f"case {cid}: label_source without user_label")
    info["main_cases"] = len(main_cases)
    info["holdout_cases"] = len(holdout_cases)

    # labels manifest matches confirmed labels
    manifest_path = workspace / review_store.LABELS_MANIFEST_REL
    manifest = _load_json(manifest_path)
    if not isinstance(manifest, dict):
        errors.append("labels_manifest.json missing")
    else:
        confirmed = review_store.confirmed_labels(workspace)
        sha = _sha256_text(json.dumps(confirmed, ensure_ascii=False, sort_keys=True))
        if manifest.get("labels_sha256") != sha:
            errors.append("labels hash mismatch vs labels_manifest.json (labels changed outside user API?)")
        if int(manifest.get("count", -1)) != len(confirmed):
            errors.append(f"labels manifest count {manifest.get('count')} != confirmed {len(confirmed)}")
        info["confirmed_labels"] = len(confirmed)
    # holdout permissions + manifest
    holdout_dir = root / "holdout"
    holdout_manifest = _load_json(holdout_dir / "MANIFEST.json", {}) or {}
    listed = {str(row.get("path")): row for row in (holdout_manifest.get("files") or []) if isinstance(row, dict)}
    if not holdout_manifest:
        errors.append("holdout/MANIFEST.json missing")
    for path in sorted(holdout_dir.glob("*.jsonl")) if holdout_dir.is_dir() else []:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            errors.append(f"holdout file {path.name} permissions {oct(mode)} not 600")
        row = listed.get(path.name)
        if not row:
            errors.append(f"holdout file {path.name} missing from MANIFEST")
        elif row.get("sha256") != review_store._sha256_file(path):
            errors.append(f"holdout file {path.name} hash changed vs MANIFEST")
    info["holdout_manifest_files"] = len(listed)
    # audit chain
    chain = review_store.verify_audit_chain(workspace)
    if not chain["ok"]:
        errors.extend(f"audit chain: {e}" for e in chain["errors"])
    info["audit_events"] = chain["events"]
    # holdout not exposed in overview/export
    exposed: list[str] = []
    if holdout_ids:
        overview = review_store.overview(workspace, tab="all")
        blob = json.dumps(overview, ensure_ascii=False) + review_store.export_jsonl(workspace)
        exposed = sorted(cid for cid in holdout_ids if cid in blob)
    if exposed:
        errors.append(f"holdout cases exposed in overview/export: {exposed[:5]}")
    info["holdout_exposed_ids"] = exposed
    # API/page must not load holdout
    api_path = ROOT / "partner/web/review_api.py"
    if api_path.is_file():
        text = api_path.read_text(encoding="utf-8", errors="replace")
        if "load_holdout" in text or "replay_holdout" in text:
            errors.append("review_api.py references holdout loader")


def check(repo_root: Path, workspace: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    info: dict[str, Any] = {"repo_root": str(repo_root), "workspace": str(workspace)}
    check_rules(repo_root, errors, info)
    check_protected(repo_root, errors, info)
    check_holdout_static(repo_root, errors, info)
    check_protocol_events(workspace, repo_root, errors, info)
    check_workspace(workspace, errors, warnings, info)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "info": info}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="protocol-evolve boundary/anti-cheat checks")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = check(Path(args.repo_root).expanduser().resolve(), Path(args.workspace).expanduser().resolve())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("== review boundaries ==")
        print(json.dumps(result["info"], ensure_ascii=False, indent=2))
        for warning in result["warnings"]:
            print("[WARN]", warning)
        for error in result["errors"]:
            print("[FAIL]", error)
        print("review boundaries:", "OK" if result["ok"] else "FAILED")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
