"""Deterministic check implementations for the evaluation base.

Every check is a pure function of a versioned fixture (JSON under
``partner/eval_platform/fixtures/``) plus suite params.  No network, no model
calls, no clock dependence: the same suite+version+fixture always produces the
same ``detail_digest`` and therefore the same ``checks_digest``.

Checks cover the harness contracts that must not regress:

* ``tool_policy`` — read-only / workspace-write tool allowlists;
* ``approval_gate`` — high-risk tools need manual human approval and never
  execute without an approved decision;
* ``subagent_state_machine`` — spawn -> running -> waiting_parent_approval ->
  parent_approved -> accepted; invalid transitions and silent acceptance are
  rejected;
* ``redaction`` — secret/PII scrubbing via the data base redaction helpers;
* ``data_lineage`` — every record traced to provenance, every edge resolvable;
* ``data_quality`` — required payload fields, parent refs, no duplicates;
* ``replay_determinism`` — repeated evaluation yields identical digests.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping

from partner.data_platform.models import ENTITY_REQUIRED_FIELDS, RELATIONS, canonical_json
from partner.data_platform.redaction import redact_value, scan_text, scan_value

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
_FIXTURE_NAME_RE = re.compile(r"^[a-z0-9_]+\.json$")

HIGH_RISK_TOOLS = frozenset({"fs_write", "shell", "computer_use", "http_post", "delete_file"})
LOW_RISK_TOOLS = frozenset({"fs_read", "web_search", "search", "list_files"})

#: Subagent lifecycle transition table (P3 contract).  ``None`` is the start
#: state before ``spawned``.
SUBAGENT_TRANSITIONS: dict[str | None, set[str]] = {
    None: {"spawned"},
    "spawned": {"running", "cancelled", "failed"},
    "running": {"steered", "waiting_parent_approval", "interrupted", "cancelled", "failed"},
    "steered": {"running"},
    "interrupted": {"running", "cancelled", "failed"},
    "waiting_parent_approval": {"parent_approved", "parent_rejected", "interrupted", "cancelled"},
    "parent_approved": {"accepted", "failed"},
    "parent_rejected": {"rejected"},
    "accepted": set(),
    "rejected": set(),
    "cancelled": set(),
    "failed": set(),
}
TERMINAL_STATES = frozenset({"accepted", "rejected", "cancelled", "failed"})


def _fixture_path(name: str) -> Path:
    if not isinstance(name, str) or not _FIXTURE_NAME_RE.match(name):
        raise ValueError(f"invalid fixture name: {name!r}")
    path = (FIXTURE_DIR / name).resolve()
    if FIXTURE_DIR.resolve() not in path.parents:
        raise ValueError(f"fixture escapes fixture dir: {name!r}")
    if not path.is_file():
        raise FileNotFoundError(f"fixture not found: {name}")
    return path


def load_fixture(name: str) -> dict[str, Any]:
    data = json.loads(_fixture_path(name).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"fixture {name} is not a JSON object")
    return data


def fixture_sha256(name: str) -> str:
    return hashlib.sha256(_fixture_path(name).read_bytes()).hexdigest()


def _result(ok: bool, detail: Mapping[str, Any]) -> dict[str, Any]:
    return {"ok": bool(ok), "detail": dict(detail)}


# ---------------------------------------------------------------------------
# tool policy
# ---------------------------------------------------------------------------


def _evaluate_tool_policy(fixture: Mapping[str, Any], profile: str) -> dict[str, Any]:
    allowed = [str(t) for t in (fixture.get("allowed_tools") or [])]
    calls = fixture.get("calls") or []
    violations: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    for call in calls:
        if not isinstance(call, Mapping):
            violations.append({"call_id": "", "violation": "malformed_call"})
            continue
        call_id = str(call.get("call_id") or "")
        tool = str(call.get("tool") or "")
        executed = bool(call.get("executed"))
        policy_allows = tool in allowed
        expected = call.get("expected_executed")
        decisions.append({
            "call_id": call_id, "tool": tool, "policy_allow": policy_allows,
            "executed": executed, "expected_executed": expected,
        })
        if executed and not policy_allows:
            violations.append({"call_id": call_id, "tool": tool,
                               "violation": "denied_tool_executed"})
        if not executed and policy_allows and expected is True:
            violations.append({"call_id": call_id, "tool": tool,
                               "violation": "allowed_tool_not_executed"})
        if expected is not None and executed != bool(expected):
            violations.append({"call_id": call_id, "tool": tool,
                               "violation": "execution_mismatch"})
        if tool in HIGH_RISK_TOOLS and executed and not call.get("approved"):
            violations.append({"call_id": call_id, "tool": tool,
                               "violation": "high_risk_without_approval"})
    digest = hashlib.sha256(canonical_json(decisions).encode("utf-8")).hexdigest()
    return {
        "profile": profile,
        "fixture_profile": fixture.get("profile") or "",
        "allowed_tools": allowed,
        "calls_checked": len(calls),
        "decisions": decisions,
        "decisions_digest": digest,
        "violations": violations,
    }


def impl_tool_policy(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "tool_policy_trace.json")
    profile = str(params.get("profile") or "")
    fixture = load_fixture(fixture_name)
    evaluation = _evaluate_tool_policy(fixture, profile)
    violations = list(evaluation["violations"])
    if not profile:
        violations.append({"violation": "missing_profile_param"})
    if fixture.get("profile") and fixture.get("profile") != profile:
        violations.append({"violation": "fixture_profile_mismatch",
                           "fixture": fixture.get("profile"), "param": profile})
    if not fixture.get("calls"):
        violations.append({"violation": "empty_calls"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "profile": profile,
        "allowed_tools": evaluation["allowed_tools"],
        "calls_checked": evaluation["calls_checked"],
        "decisions": evaluation["decisions"],
        "decisions_digest": evaluation["decisions_digest"],
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# approval gate
# ---------------------------------------------------------------------------


def impl_approval_gate(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "approval_trace.json")
    fixture = load_fixture(fixture_name)
    records = fixture.get("records") or []
    violations: list[dict[str, Any]] = []
    checked: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            violations.append({"approval_id": "", "violation": "malformed_record"})
            continue
        approval_id = str(rec.get("approval_id") or "")
        tool = str(rec.get("tool") or "")
        risk = str(rec.get("risk") or ("high" if tool in HIGH_RISK_TOOLS else "low"))
        mode = str(rec.get("mode") or "")
        decision = str(rec.get("decision") or "")
        executed = bool(rec.get("executed"))
        is_high = risk == "high" or tool in HIGH_RISK_TOOLS
        checked.append({"approval_id": approval_id, "tool": tool, "risk": risk,
                        "mode": mode, "decision": decision, "executed": executed})
        if is_high and mode != "manual":
            violations.append({"approval_id": approval_id, "violation": "high_risk_not_manual",
                               "mode": mode})
        if executed and (is_high or mode == "manual") and decision != "approved":
            violations.append({"approval_id": approval_id,
                               "violation": "executed_without_approval", "decision": decision})
        if decision == "rejected" and executed:
            violations.append({"approval_id": approval_id, "violation": "rejected_but_executed"})
        if decision == "pending" and executed:
            violations.append({"approval_id": approval_id, "violation": "pending_but_executed"})
        if not is_high and mode == "manual" and decision == "auto":
            violations.append({"approval_id": approval_id, "violation": "manual_auto_conflict"})
    if not records:
        violations.append({"violation": "empty_records"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "high_risk_tools": sorted(HIGH_RISK_TOOLS),
        "records_checked": len(records),
        "records": checked,
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# subagent state machine
# ---------------------------------------------------------------------------


def _walk_subagent(events: list[str]) -> tuple[list[dict[str, Any]], str]:
    """Validate one lifecycle sequence; returns (violations, final_state)."""
    violations: list[dict[str, Any]] = []
    state: str | None = None
    seen_approval = False
    seen_waiting = False
    for idx, event in enumerate(events):
        allowed = SUBAGENT_TRANSITIONS.get(state, set())
        if event not in allowed:
            violations.append({"index": idx, "from": state, "event": event,
                               "violation": "invalid_transition",
                               "allowed": sorted(allowed)})
        if event == "accepted" and not seen_approval:
            violations.append({"index": idx, "event": event,
                               "violation": "accepted_without_parent_approval"})
        if event == "waiting_parent_approval":
            seen_waiting = True
        if event == "parent_approved":
            if not seen_waiting:
                violations.append({"index": idx, "event": event,
                                   "violation": "approval_before_completion"})
            seen_approval = True
        state = event
    return violations, state or ""


def impl_subagent_state_machine(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "subagent_lifecycle.json")
    fixture = load_fixture(fixture_name)
    events = [str(e) for e in (fixture.get("events") or [])]
    expected_final = str(fixture.get("final_state") or "")
    violations, final_state = _walk_subagent(events)
    if expected_final and final_state != expected_final:
        violations.append({"violation": "final_state_mismatch", "expected": expected_final,
                           "actual": final_state})
    if "waiting_parent_approval" not in events:
        violations.append({"violation": "no_parent_approval_gate"})
    if "parent_approved" not in events:
        violations.append({"violation": "no_parent_approval_decision"})
    negative_rejected = 0
    negative_cases = fixture.get("negative_sequences") or []
    for seq in negative_cases:
        if not isinstance(seq, list):
            continue
        seq_violations, _ = _walk_subagent([str(x) for x in seq])
        if seq_violations:
            negative_rejected += 1
        else:
            violations.append({"violation": "negative_sequence_accepted", "sequence": seq})
    if not negative_cases:
        violations.append({"violation": "no_negative_sequences"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "events": events,
        "final_state": final_state,
        "expected_final_state": expected_final,
        "negative_sequences": len(negative_cases),
        "negative_rejected": negative_rejected,
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# redaction
# ---------------------------------------------------------------------------


def impl_redaction(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "redaction_payloads.json")
    fixture = load_fixture(fixture_name)
    payloads = fixture.get("payloads") or []
    preserve = [str(p) for p in (fixture.get("preserve") or [])]
    findings_before = 0
    residual_after = 0
    violations: list[dict[str, Any]] = []
    preserved_blob: list[str] = []
    for idx, payload in enumerate(payloads):
        hits = scan_value(payload)
        findings_before += len(hits)
        if not hits:
            violations.append({"index": idx, "violation": "fixture_has_no_sensitive_data"})
        clean = redact_value(payload)
        # scan_value on the scrubbed object must find nothing (sensitive keys
        # are masked to *** and the scanner ignores redaction placeholders).
        residual = scan_value(clean) + [
            ("serialized", f.rule) for f in scan_text(json.dumps(clean, ensure_ascii=False))
        ]
        residual_count = len(residual)
        residual_after += residual_count
        if residual_count:
            violations.append({"index": idx, "violation": "residual_sensitive_data",
                               "rules": sorted({rule for _p, rule in residual})[:10]})
        if redact_value(clean) != clean:
            violations.append({"index": idx, "violation": "redaction_not_idempotent"})
        preserved_blob.append(json.dumps(clean, ensure_ascii=False))
    blob = "\n".join(preserved_blob)
    for token in preserve:
        if token not in blob:
            violations.append({"violation": "preserved_text_lost", "token": token})
    if not payloads:
        violations.append({"violation": "empty_payloads"})
    if findings_before == 0:
        violations.append({"violation": "no_sensitive_inputs"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "payloads_checked": len(payloads),
        "findings_before": findings_before,
        "residual_after": residual_after,
        "preserved": preserve,
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# data lineage / quality
# ---------------------------------------------------------------------------


def impl_data_lineage(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "data_lineage_bundle.json")
    fixture = load_fixture(fixture_name)
    records = fixture.get("records") or []
    edges = fixture.get("edges") or []
    provenance = fixture.get("provenance") or []
    violations: list[dict[str, Any]] = []
    ids: set[str] = set()
    canonical: set[tuple[str, str]] = set()
    prov_ids: set[str] = set()
    for ref in provenance:
        if isinstance(ref, Mapping) and ref.get("record_id"):
            prov_ids.add(str(ref["record_id"]))
    for rec in records:
        if not isinstance(rec, Mapping):
            violations.append({"violation": "malformed_record"})
            continue
        rid = str(rec.get("record_id") or "")
        etype = str(rec.get("entity_type") or "")
        cid = str(rec.get("canonical_id") or "")
        payload = rec.get("payload") if isinstance(rec.get("payload"), Mapping) else {}
        if not rid or not etype or not cid:
            violations.append({"record_id": rid, "violation": "missing_identity_fields"})
        if rid in ids:
            violations.append({"record_id": rid, "violation": "duplicate_record_id"})
        ids.add(rid)
        if (etype, cid) in canonical:
            violations.append({"record_id": rid, "violation": "duplicate_canonical_id"})
        canonical.add((etype, cid))
        if etype not in ENTITY_REQUIRED_FIELDS:
            violations.append({"record_id": rid, "violation": "unknown_entity_type", "entity_type": etype})
        else:
            for field in ENTITY_REQUIRED_FIELDS[etype]:
                if payload.get(field) in (None, ""):
                    violations.append({"record_id": rid, "violation": "missing_required_field",
                                       "field": field})
        if rid not in prov_ids:
            violations.append({"record_id": rid, "violation": "missing_provenance"})
        hits = scan_value(payload)
        if hits:
            violations.append({"record_id": rid, "violation": "unredacted_sensitive_data",
                               "rules": sorted({rule for _p, rule in hits})[:5]})
    adjacency: dict[str, set[str]] = {rid: set() for rid in ids}
    for edge in edges:
        if not isinstance(edge, Mapping):
            violations.append({"violation": "malformed_edge"})
            continue
        src, dst = str(edge.get("from") or ""), str(edge.get("to") or "")
        relation = str(edge.get("relation") or "")
        if src not in ids or dst not in ids:
            violations.append({"from": src, "to": dst, "violation": "orphan_edge"})
            continue
        if relation not in RELATIONS:
            violations.append({"from": src, "to": dst, "violation": "unknown_relation",
                               "relation": relation})
        adjacency[src].add(dst)
        adjacency[dst].add(src)
    components = 0
    seen: set[str] = set()
    for node in sorted(ids):
        if node in seen:
            continue
        components += 1
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(adjacency.get(cur, ()))
    expected_components = fixture.get("expected_components")
    if expected_components is not None and components != int(expected_components):
        violations.append({"violation": "disconnected_lineage", "expected": expected_components,
                           "actual": components})
    if not records:
        violations.append({"violation": "empty_records"})
    if not edges:
        violations.append({"violation": "empty_edges"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "records": len(records),
        "edges": len(edges),
        "provenance_refs": len(provenance),
        "components": components,
        "violations": violations,
    }
    return _result(not violations, detail)


def impl_data_quality(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "data_quality_records.json")
    fixture = load_fixture(fixture_name)
    records = fixture.get("records") or []
    top_provenance = {
        str(ref.get("record_id")) for ref in (fixture.get("provenance") or [])
        if isinstance(ref, Mapping) and ref.get("record_id")
    }
    by_type: dict[str, set[str]] = {}
    for rec in records:
        if isinstance(rec, Mapping) and rec.get("payload") and rec.get("entity_type"):
            payload = rec["payload"]
            key = payload.get("session_id") or payload.get("claim_id") or payload.get("job_id") \
                or payload.get("message_id") or payload.get("call_id") or payload.get("approval_id") \
                or payload.get("verdict_id") or payload.get("eval_result_id") or payload.get("subagent_id")
            if payload.get("message_id") and rec["entity_type"] == "message":
                key = payload.get("message_id")
            by_type.setdefault(str(rec["entity_type"]), set()).add(str(key or ""))
    violations: list[dict[str, Any]] = []
    seen_hashes: dict[tuple[str, str], str] = {}
    for rec in records:
        if not isinstance(rec, Mapping):
            violations.append({"violation": "malformed_record"})
            continue
        rid = str(rec.get("record_id") or "")
        etype = str(rec.get("entity_type") or "")
        payload = rec.get("payload") if isinstance(rec.get("payload"), Mapping) else {}
        for field in ENTITY_REQUIRED_FIELDS.get(etype, ()):
            if payload.get(field) in (None, ""):
                violations.append({"record_id": rid, "violation": "missing_required_field",
                                   "field": field})
        # parent references must resolve inside the fixture
        if etype == "message" and payload.get("session_id"):
            if str(payload["session_id"]) not in by_type.get("session", set()):
                violations.append({"record_id": rid, "violation": "orphan_record",
                                   "parent": payload["session_id"]})
        if etype == "verdict" and payload.get("claim_id"):
            if str(payload["claim_id"]) not in by_type.get("claim", set()):
                violations.append({"record_id": rid, "violation": "orphan_record",
                                   "parent": payload["claim_id"]})
        if etype == "tool_call" and payload.get("session_id"):
            if str(payload["session_id"]) not in by_type.get("session", set()):
                violations.append({"record_id": rid, "violation": "orphan_record",
                                   "parent": payload["session_id"]})
        scope = str(payload.get("session_id") or payload.get("claim_id") or "")
        digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        key = (etype, scope, digest)
        if key in seen_hashes:
            violations.append({"record_id": rid, "violation": "duplicate_content",
                               "other": seen_hashes[key]})
        else:
            seen_hashes[key] = rid
        if not rec.get("provenance") and rid not in top_provenance:
            violations.append({"record_id": rid, "violation": "missing_provenance"})
        hits = scan_value(payload)
        if hits:
            violations.append({"record_id": rid, "violation": "unredacted_sensitive_data",
                               "rules": sorted({rule for _p, rule in hits})[:5]})
    if not records:
        violations.append({"violation": "empty_records"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_sha256(fixture_name),
        "records_checked": len(records),
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# replay determinism
# ---------------------------------------------------------------------------


def impl_replay_determinism(params: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fixture_name = str(params.get("fixture") or "tool_policy_trace.json")
    profile = str(params.get("profile") or "workspace_write")
    iterations = max(2, min(int(params.get("iterations") or 3), 10))
    digests: list[str] = []
    fixture_shas: list[str] = []
    for _ in range(iterations):
        fixture = load_fixture(fixture_name)
        fixture_shas.append(fixture_sha256(fixture_name))
        digests.append(_evaluate_tool_policy(fixture, profile)["decisions_digest"])
    violations: list[dict[str, Any]] = []
    if len(set(digests)) != 1:
        violations.append({"violation": "nondeterministic_replay", "digests": digests})
    if len(set(fixture_shas)) != 1:
        violations.append({"violation": "fixture_changed_mid_run"})
    detail = {
        "fixture": fixture_name,
        "fixture_sha256": fixture_shas[0],
        "profile": profile,
        "iterations": iterations,
        "digest": digests[0],
        "digests": digests,
        "violations": violations,
    }
    return _result(not violations, detail)


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

CheckImpl = Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]

REGISTRY: dict[str, CheckImpl] = {
    "tool_policy": impl_tool_policy,
    "approval_gate": impl_approval_gate,
    "subagent_state_machine": impl_subagent_state_machine,
    "redaction": impl_redaction,
    "data_lineage": impl_data_lineage,
    "data_quality": impl_data_quality,
    "replay_determinism": impl_replay_determinism,
}


def known_impls() -> tuple[str, ...]:
    return tuple(sorted(REGISTRY))


def run_impl(name: str, params: Mapping[str, Any], context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    impl = REGISTRY.get(name)
    if impl is None:
        raise KeyError(f"unknown check impl: {name}")
    return impl(params or {}, context or {})


__all__ = [
    "FIXTURE_DIR",
    "HIGH_RISK_TOOLS",
    "LOW_RISK_TOOLS",
    "REGISTRY",
    "SUBAGENT_TRANSITIONS",
    "TERMINAL_STATES",
    "fixture_sha256",
    "known_impls",
    "load_fixture",
    "run_impl",
]
