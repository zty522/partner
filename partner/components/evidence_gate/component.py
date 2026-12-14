"""Deterministic evidence gate component (independent of Partner host code).

This module intentionally imports only the Python standard library and local
files in this component directory.  It evaluates a frozen evidence contract:
contract completeness, same-task/same-budget/same-model baseline and candidate
arms, held-out metrics, structured prediction-vs-actual outcome, independent
reviewer source, evidence sha256 values, a host/ledger hash chain plus external
anchor, and an append-only gate ledger of its own.

LLM text (``llm_notes``) is recorded as auxiliary only; it never determines the
verdict.  ``record_only`` is the default and never blocks; ``enforce`` marks a
non-promoted verdict as blocked for the caller to enforce.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

try:  # package import (``partner.components.evidence_gate``)
    from .json_schema import validate as _schema_validate
except ImportError:  # component registry loads component.py as a standalone module
    import importlib.util as _importlib_util

    _schema_module_path = Path(__file__).with_name("json_schema.py")
    _spec = _importlib_util.spec_from_file_location("_evidence_gate_json_schema", _schema_module_path)
    _schema_module = _importlib_util.module_from_spec(_spec)
    assert _spec and _spec.loader
    _spec.loader.exec_module(_schema_module)
    _schema_validate = _schema_module.validate

COMPONENT_NAME = "evidence_gate"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "policy"
COMPONENT_SUMMARY = (
    "独立证据门组件：以确定性规则校验契约完整性、同题同预算同模型对照、held-out、"
    "结构化 outcome、异源 reviewer、证据 sha256 与账本外部锚，输出可审计的 promotion.verdict。"
)
EVENT_EVIDENCE_RECORDED = "evidence.recorded"
EVENT_PROMOTION_VERDICT = "promotion.verdict"
EMITTED_EVENTS = (EVENT_EVIDENCE_RECORDED, EVENT_PROMOTION_VERDICT)
MODES = ("record_only", "enforce")
DEFAULT_MODE = "record_only"
DEFAULT_ANCHOR_DIR = "/var/tmp/evidence_gate_anchors"
ANCHOR_ENV = "PARTNER_EVIDENCE_GATE_ANCHOR_DIR"
MODE_ENV = "PARTNER_EVIDENCE_GATE_MODE"

_SCHEMA_DIR = Path(__file__).resolve().parent
_SCHEMA_FILES = {
    "contract": "contract.schema.json",
    "ledger": "ledger-entry.schema.json",
    "verdict": "verdict.schema.json",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_text(_canonical(value))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _schema(name: str) -> dict[str, Any]:
    return json.loads((_SCHEMA_DIR / _SCHEMA_FILES[name]).read_text(encoding="utf-8"))


def _resolve(workspace: Path, raw: Any) -> Path:
    path = Path(str(raw or "")).expanduser()
    return path if path.is_absolute() else (workspace / path)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class EvidenceGateComponent:
    """Policy component implementing the deterministic evidence gate."""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Any = None

    def __init__(self, ctx: Any = None) -> None:
        self.ctx = ctx
        self.workspace = Path(getattr(ctx, "workspace", None) or os.getcwd()).expanduser().resolve()
        settings = dict(getattr(ctx, "settings", None) or {})
        self.settings = settings
        configured = str(settings.get("mode") or os.environ.get(MODE_ENV) or DEFAULT_MODE).strip()
        self.mode = configured if configured in MODES else DEFAULT_MODE
        self.anchor_dir = Path(
            settings.get("anchor_dir") or os.environ.get(ANCHOR_ENV) or DEFAULT_ANCHOR_DIR
        ).expanduser()
        self.started = False
        self.evaluations = 0
        self.emitted: list[dict[str, Any]] = []
        self._verdicts: list[dict[str, Any]] = []

    # ── protocol lifecycle ─────────────────────────────────────────────
    def start(self) -> dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name, "mode": self.mode}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> dict[str, Any]:
        return {"status": "ok" if self.started else "stopped", "name": self.name,
                "version": self.version, "mode": self.mode, "evaluations": self.evaluations,
                "emitted": len(self.emitted)}

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "kind": self.kind,
            "summary": COMPONENT_SUMMARY, "provides": ["policy:evidence_gate@1"],
            "started": self.started, "mode": self.mode,
            "modes": list(MODES),
            "emits": list(EMITTED_EVENTS),
            "schemas": {key: str(_SCHEMA_DIR / filename) for key, filename in _SCHEMA_FILES.items()},
            "api": ["evaluate", "on_event", "drain_events", "health", "describe"],
            "boundary": "stdlib + local component files only; host glue lives in partner/events/evidence_gate.py",
        }

    # ── public API ─────────────────────────────────────────────────────
    def drain_events(self) -> list[dict[str, Any]]:
        events, self.emitted = list(self.emitted), []
        return events

    def evaluate(self, contract: Mapping[str, Any], *, mode: str | None = None,
                 existing_promotion: str = "", workspace: Path | str | None = None,
                 write_ledger: bool = True) -> dict[str, Any]:
        """Evaluate one frozen contract and emit evidence/verdict events."""

        effective_mode = str(mode or self.mode or DEFAULT_MODE).strip()
        if effective_mode not in MODES:
            effective_mode = DEFAULT_MODE
        ws = Path(workspace or self.workspace).expanduser().resolve()
        contract_dict = dict(contract) if isinstance(contract, Mapping) else {}
        contract_sha = _sha256_json(contract_dict)
        checks: list[dict[str, Any]] = []

        def add(name: str, status: str, reason: str = "", details: dict | None = None) -> None:
            checks.append({"name": name, "status": status, "ok": status == "pass",
                           "reason": reason or "", "details": details or {}})

        schema_errors = _schema_validate(contract_dict, _schema("contract"))
        if schema_errors:
            add("contract_completeness", "missing",
                "contract schema incomplete/invalid: " + "; ".join(schema_errors[:6]),
                {"errors": schema_errors[:20]})
        else:
            add("contract_completeness", "pass", "contract conforms to v1 schema")

        subject = contract_dict.get("subject") if isinstance(contract_dict.get("subject"), dict) else {}
        subject_id = str(subject.get("subject_id") or "unknown")
        candidate_id = str(subject.get("candidate_id") or "unknown")

        evidence_result = self._check_evidence(ws, contract_dict)
        evidence_refs = list(evidence_result["details"].get("refs") or [])
        add("evidence_sha256", evidence_result["status"], evidence_result["reason"],
            evidence_result["details"])

        arms_result = self._check_arms(contract_dict)
        add("paired_arms", arms_result["status"], arms_result["reason"], arms_result["details"])

        held_result = self._check_held_out(contract_dict)
        add("held_out", held_result["status"], held_result["reason"], held_result["details"])

        outcome_result = self._check_outcome(ws, contract_dict)
        add("outcome_contract", outcome_result["status"], outcome_result["reason"],
            outcome_result["details"])

        review_result = self._check_review(contract_dict)
        add("independent_review", review_result["status"], review_result["reason"],
            review_result["details"])

        feature = contract_dict.get("feature_acceptance")
        if feature is not None:
            feature_result = self._check_feature_acceptance(feature)
            add("feature_acceptance", feature_result["status"], feature_result["reason"],
                feature_result["details"])

        ledger_result = self._check_host_ledger(ws, contract_dict)
        add("ledger_chain_anchor", ledger_result["status"], ledger_result["reason"],
            ledger_result["details"])

        verdict, reasons = self._combine(checks)
        verdict_id = "evv_" + uuid.uuid4().hex[:16]
        reviewer_source = review_result["details"].get("reviewer_source") or {}
        auxiliary = {
            "llm_notes": list(contract_dict.get("llm_notes") or []),
            "auxiliary_source": review_result["details"].get("auxiliary_source") or {},
            "note": "LLM notes are advisory only and never determine the verdict",
        }
        gate_ledger = {"path": "", "chain_ok": True, "anchor_ok": True, "entries": []}
        if write_ledger:
            gate_ledger, ledger_error = self._write_gate_ledger(
                ws, verdict_id, contract_sha, subject_id, candidate_id, effective_mode,
                verdict, evidence_refs, checks, reasons)
            if ledger_error:
                add("gate_ledger", "missing", ledger_error, gate_ledger)
                verdict, reasons = self._combine(checks)

        result = {
            "schema_version": 1,
            "verdict_id": verdict_id,
            "contract_id": str(contract_dict.get("contract_id") or ""),
            "subject_id": subject_id,
            "candidate_id": candidate_id,
            "verdict": verdict,
            "mode": effective_mode,
            "enforced": effective_mode == "enforce",
            "promotion_allowed": verdict == "promoted",
            "blocked": effective_mode == "enforce" and verdict != "promoted",
            "effect": ("recorded_only" if effective_mode == "record_only"
                       else ("allowed" if verdict == "promoted" else "blocked")),
            "contract_sha256": contract_sha,
            "generated_at": _now(),
            "checks": checks,
            "reasons": reasons,
            "reviewer_source": reviewer_source,
            "evidence_refs": evidence_refs,
            "auxiliary": auxiliary,
            "gate_ledger": gate_ledger,
            "component": {"name": self.name, "version": self.version},
        }
        if existing_promotion:
            existing = str(existing_promotion)
            result["divergence"] = {
                "existing_promotion": existing,
                "gate_verdict": verdict,
                "differs": existing != verdict,
                "note": ("record_only: existing promotion unchanged; divergence recorded"
                         if effective_mode == "record_only"
                         else "enforce: non-promoted gate verdict blocks the promotion"),
            }
        schema_errors = _schema_validate(result, _schema("verdict"))
        if schema_errors:  # pragma: no cover - internal invariant
            result["reasons"] = list(result.get("reasons") or []) + [
                "verdict schema error: " + "; ".join(schema_errors[:4])]
        self.evaluations += 1
        self._verdicts.append(result)
        self._emit(EVENT_EVIDENCE_RECORDED, {
            "entry_kind": EVENT_EVIDENCE_RECORDED, "verdict_id": verdict_id,
            "contract_sha256": contract_sha, "evidence_refs": evidence_refs,
            "checks_digest": _sha256_json(checks), "gate_ledger": gate_ledger,
        })
        self._emit(EVENT_PROMOTION_VERDICT, result)
        return result

    def on_event(self, event: Mapping[str, Any]) -> dict[str, Any] | None:
        """Event-protocol entrypoint: consume a normalized host event.

        Expected shape: ``{"event_name": ..., "payload": {...}}``.  Only events
        carrying a ``contract`` are evaluated; other events are ignored.
        """

        if not isinstance(event, Mapping):
            return None
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        contract = payload.get("contract") or event.get("contract")
        if not isinstance(contract, Mapping):
            return None
        mode = event.get("mode") or payload.get("mode")
        return self.evaluate(contract, mode=str(mode) if mode else None,
                             existing_promotion=str(payload.get("existing_promotion") or event.get("existing_promotion") or ""))

    # ── deterministic checks ───────────────────────────────────────────
    @staticmethod
    def _combine(checks: list[dict[str, Any]]) -> tuple[str, list[str]]:
        fails = [c for c in checks if c["status"] == "fail"]
        missing = [c for c in checks if c["status"] == "missing"]
        reasons = [f"{c['name']}: {c['reason']}" for c in fails + missing if c.get("reason")]
        if fails:
            return "rejected", reasons
        if missing:
            return "inconclusive", reasons
        return "promoted", reasons

    def _check_evidence(self, ws: Path, contract: Mapping[str, Any]) -> dict[str, Any]:
        rows = contract.get("evidence")
        if not isinstance(rows, list) or not rows:
            return {"status": "missing", "reason": "evidence list is empty",
                    "details": {"files": 0}}
        refs: list[str] = []
        missing: list[str] = []
        mismatch: list[str] = []
        for row in rows:
            if not isinstance(row, Mapping):
                missing.append("non-object evidence row")
                continue
            raw = str(row.get("path") or "")
            expected = str(row.get("sha256") or "").lower()
            path = _resolve(ws, raw)
            refs.append(str(path))
            if not raw or not path.is_file():
                missing.append(raw or "(empty path)")
                continue
            actual = _sha256_file(path)
            if actual != expected:
                mismatch.append(f"{raw}: expected {expected[:12]}… got {actual[:12]}…")
        if mismatch:
            return {"status": "fail", "reason": "evidence sha256 mismatch: " + "; ".join(mismatch),
                    "details": {"files": len(rows), "mismatch": mismatch, "missing": missing}}
        if missing:
            return {"status": "missing", "reason": "evidence file missing: " + "; ".join(missing),
                    "details": {"files": len(rows), "missing": missing}}
        return {"status": "pass", "reason": f"{len(rows)} evidence files verified",
                "details": {"files": len(rows), "refs": refs}}

    def _check_arms(self, contract: Mapping[str, Any]) -> dict[str, Any]:
        base = contract.get("baseline") if isinstance(contract.get("baseline"), Mapping) else {}
        cand = contract.get("candidate") if isinstance(contract.get("candidate"), Mapping) else {}
        problems: list[str] = []
        missing: list[str] = []
        for arm_name, arm in (("baseline", base), ("candidate", cand)):
            if not arm:
                missing.append(f"{arm_name} arm missing")
                continue
            if arm.get("executed") is not True:
                missing.append(f"{arm_name} was not executed")
            for field in ("task_digest", "budget_fingerprint", "model_fingerprint"):
                if not str(arm.get(field) or "").strip():
                    missing.append(f"{arm_name}.{field} missing")
        for field in ("task_digest", "budget_fingerprint", "model_fingerprint"):
            b, c = base.get(field), cand.get(field)
            if b and c and str(b) != str(c):
                problems.append(f"{field} differs: baseline={b} candidate={c}")
        if missing and not problems:
            return {"status": "missing", "reason": "; ".join(missing),
                    "details": {"problems": problems, "missing": missing}}
        if problems:
            return {"status": "fail", "reason": "; ".join(problems),
                    "details": {"problems": problems, "missing": missing}}
        return {"status": "pass", "reason": "baseline and candidate share task, budget and model fingerprints",
                "details": {"task_digest": base.get("task_digest"),
                            "budget_fingerprint": base.get("budget_fingerprint"),
                            "model_fingerprint": base.get("model_fingerprint")}}

    def _check_held_out(self, contract: Mapping[str, Any]) -> dict[str, Any]:
        held = contract.get("held_out") if isinstance(contract.get("held_out"), Mapping) else {}
        tests = held.get("tests") if isinstance(held.get("tests"), list) else []
        b = held.get("baseline") if isinstance(held.get("baseline"), Mapping) else {}
        c = held.get("candidate") if isinstance(held.get("candidate"), Mapping) else {}
        missing: list[str] = []
        if not tests:
            missing.append("held_out.tests is empty")
        bt, bp = _number(b.get("total")), _number(b.get("passed"))
        ct, cp = _number(c.get("total")), _number(c.get("passed"))
        for name, total, passed in (("baseline", bt, bp), ("candidate", ct, cp)):
            if total is None or passed is None:
                missing.append(f"held_out.{name} total/passed missing")
            elif total <= 0 or total != int(total) or passed < 0 or passed > total:
                missing.append(f"held_out.{name} counts invalid")
        if missing:
            return {"status": "missing", "reason": "; ".join(missing),
                    "details": {"tests": tests, "baseline": dict(b), "candidate": dict(c)}}
        assert bt is not None and bp is not None and ct is not None and cp is not None
        if int(bt) != int(ct):
            return {"status": "fail", "reason": f"held-out totals differ: {int(bt)} vs {int(ct)}",
                    "details": {"baseline": dict(b), "candidate": dict(c)}}
        if cp < bp:
            return {"status": "fail",
                    "reason": f"candidate held-out pass {int(cp)}/{int(ct)} regressed from {int(bp)}/{int(bt)}",
                    "details": {"baseline": dict(b), "candidate": dict(c)}}
        return {"status": "pass",
                "reason": f"held-out {int(bp)}/{int(bt)} -> {int(cp)}/{int(ct)} across {len(tests)} tests",
                "details": {"tests": tests, "baseline": dict(b), "candidate": dict(c)}}

    def _check_outcome(self, ws: Path, contract: Mapping[str, Any]) -> dict[str, Any]:
        outcome = contract.get("outcome_contract")
        if not isinstance(outcome, Mapping) or not outcome:
            return {"status": "missing", "reason": "structured outcome_contract missing",
                    "details": {}}
        required = ("metric", "predicted", "criterion", "actual", "artifact")
        missing = [key for key in required if key not in outcome]
        if missing:
            return {"status": "missing", "reason": "outcome_contract missing fields: " + ", ".join(missing),
                    "details": {"missing": missing}}
        artifact = outcome.get("artifact") if isinstance(outcome.get("artifact"), Mapping) else {}
        raw = str(artifact.get("path") or "")
        expected_sha = str(artifact.get("sha256") or "").lower()
        path = _resolve(ws, raw)
        if not raw or not path.is_file():
            return {"status": "missing", "reason": f"outcome artifact missing: {raw or '(empty)'}",
                    "details": {"artifact": raw}}
        try:
            actual_sha = _sha256_file(path)
        except OSError as exc:
            return {"status": "missing", "reason": f"outcome artifact unreadable: {exc}",
                    "details": {"artifact": raw}}
        if actual_sha != expected_sha:
            return {"status": "fail", "reason": "outcome artifact sha256 mismatch",
                    "details": {"artifact": raw, "expected": expected_sha, "actual": actual_sha}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"status": "fail", "reason": f"outcome artifact is not valid JSON: {exc}",
                    "details": {"artifact": raw}}
        value_path = str(outcome.get("value_path") or "").strip()
        actual_value: Any = data
        if value_path:
            for part in value_path.split("."):
                if not isinstance(actual_value, Mapping) or part not in actual_value:
                    return {"status": "fail",
                            "reason": f"outcome value_path not found: {value_path}",
                            "details": {"artifact": raw, "value_path": value_path}}
                actual_value = actual_value[part]
        elif isinstance(actual_value, Mapping):
            for key in ("actual", "value", "metric_value"):
                if key in actual_value:
                    actual_value = actual_value[key]
                    break
            else:
                return {"status": "fail", "reason": "outcome artifact has no actual/value/metric_value",
                        "details": {"artifact": raw}}
        actual = _number(actual_value)
        if actual is None:
            return {"status": "fail", "reason": "outcome actual value is not numeric",
                    "details": {"value": actual_value}}
        declared = _number(outcome.get("actual"))
        if declared is None:
            return {"status": "fail", "reason": "outcome_contract.actual must be numeric",
                    "details": {}}
        if abs(actual - declared) > 1e-9:
            return {"status": "fail",
                    "reason": f"declared actual {declared} != artifact actual {actual}",
                    "details": {"declared": declared, "artifact": actual}}
        criterion = outcome.get("criterion") if isinstance(outcome.get("criterion"), Mapping) else {}
        op = str(criterion.get("op") or "").strip().lower()
        target = _number(criterion.get("target"))
        low = _number(criterion.get("min"))
        high = _number(criterion.get("max"))
        if op in {"gte", "lte", "gt", "lt", "eq"} and target is None:
            return {"status": "missing", "reason": f"criterion target required for {op}",
                    "details": {}}
        if op in {"in_range", "between"} and (low is None or high is None):
            return {"status": "missing", "reason": "criterion min/max required for range",
                    "details": {}}
        passed = {
            "gte": target is not None and actual >= target,
            "lte": target is not None and actual <= target,
            "gt": target is not None and actual > target,
            "lt": target is not None and actual < target,
            "eq": target is not None and abs(actual - target) <= 1e-9,
            "in_range": low is not None and high is not None and low <= actual <= high,
            "between": low is not None and high is not None and low <= actual <= high,
        }.get(op)
        if passed is None:
            return {"status": "fail", "reason": f"unsupported criterion op: {op or 'missing'}",
                    "details": {}}
        if not passed:
            return {"status": "fail", "reason": f"actual {actual} does not satisfy {op}",
                    "details": {"criterion": dict(criterion), "actual": actual}}
        direction = str(outcome.get("direction") or "").strip().lower()
        baseline_value = _number(outcome.get("baseline_value"))
        if direction in {"increase", "decrease", "equal"}:
            if baseline_value is None:
                return {"status": "missing", "reason": "direction requires baseline_value",
                        "details": {}}
            if direction == "increase" and not actual > baseline_value:
                return {"status": "fail", "reason": f"actual {actual} did not increase from {baseline_value}",
                        "details": {}}
            if direction == "decrease" and not actual < baseline_value:
                return {"status": "fail", "reason": f"actual {actual} did not decrease from {baseline_value}",
                        "details": {}}
            if direction == "equal" and abs(actual - baseline_value) > 1e-9:
                return {"status": "fail", "reason": f"actual {actual} != baseline {baseline_value}",
                        "details": {}}
        return {"status": "pass", "reason": f"outcome {outcome.get('metric')} actual={actual} passes {op}",
                "details": {"metric": outcome.get("metric"), "actual": actual,
                            "artifact": raw, "sha256": actual_sha}}

    def _check_review(self, contract: Mapping[str, Any]) -> dict[str, Any]:
        review = contract.get("review") if isinstance(contract.get("review"), Mapping) else {}
        generator = contract.get("generator") if isinstance(contract.get("generator"), Mapping) else {}
        if not review:
            return {"status": "missing", "reason": "review evidence missing",
                    "details": {"reviewer_source": {}}}
        source = review.get("reviewer_source") if isinstance(review.get("reviewer_source"), Mapping) else {}
        if not source:
            return {"status": "missing", "reason": "review.reviewer_source missing",
                    "details": {"reviewer_source": {}}}
        missing = [key for key in ("kind", "provider", "model") if not str(source.get(key) or "").strip()]
        if missing:
            return {"status": "missing",
                    "reason": "reviewer_source missing fields: " + ", ".join(missing),
                    "details": {"reviewer_source": dict(source)}}
        if source.get("kind") == "rules" and not str(source.get("rule_set") or "").strip():
            return {"status": "missing", "reason": "rules reviewer requires rule_set",
                    "details": {"reviewer_source": dict(source)}}
        gen_kind = str(generator.get("kind") or "")
        gen_provider = str(generator.get("provider") or "")
        gen_model = str(generator.get("model") or "")
        rev_kind = str(source.get("kind") or "")
        rev_provider = str(source.get("provider") or "")
        rev_model = str(source.get("model") or "")
        same_weight = (gen_kind == rev_kind and gen_provider == rev_provider and gen_model == rev_model)
        if same_weight:
            return {"status": "fail",
                    "reason": ("reviewer_source is same-source as candidate generator; "
                               "same-source review is auxiliary only"),
                    "details": {"reviewer_source": dict(source),
                                "generator": dict(generator), "independent": False}}
        if review.get("accepted") is not True:
            return {"status": "fail",
                    "reason": "independent reviewer rejected candidate: "
                              + "; ".join(str(x) for x in (review.get("problems") or []))[:300],
                    "details": {"reviewer_source": dict(source), "independent": True}}
        auxiliary = review.get("auxiliary_source") if isinstance(review.get("auxiliary_source"), Mapping) else {}
        return {"status": "pass",
                "reason": f"independent reviewer {rev_kind}/{rev_provider}/{rev_model} accepted",
                "details": {"reviewer_source": dict(source), "independent": True,
                            "auxiliary_source": dict(auxiliary)}}

    def _check_feature_acceptance(self, feature: Any) -> dict[str, Any]:
        if not isinstance(feature, Mapping):
            return {"status": "missing", "reason": "feature_acceptance must be an object",
                    "details": {}}
        checks = feature.get("checks")
        if not isinstance(checks, list) or not checks:
            return {"status": "missing", "reason": "feature_acceptance.checks is empty",
                    "details": {}}
        results = []
        bad_missing = []
        bad_fail = []
        for row in checks:
            if not isinstance(row, Mapping) or not str(row.get("test_name") or "").strip():
                bad_missing.append("invalid check row")
                continue
            baseline_failed = row.get("baseline_failed")
            candidate_passed = row.get("candidate_passed")
            if baseline_failed is None or candidate_passed is None:
                bad_missing.append(f"{row.get('test_name')}: missing boolean results")
                continue
            if baseline_failed is not True or candidate_passed is not True:
                bad_fail.append(f"{row.get('test_name')}: baseline_failed={baseline_failed}, candidate_passed={candidate_passed}")
            results.append({"test_name": row.get("test_name"),
                            "baseline_failed": baseline_failed, "candidate_passed": candidate_passed})
        if bad_missing:
            return {"status": "missing", "reason": "; ".join(bad_missing),
                    "details": {"checks": results}}
        if bad_fail:
            return {"status": "fail", "reason": "feature behavior acceptance failed: " + "; ".join(bad_fail),
                    "details": {"checks": results}}
        return {"status": "pass", "reason": f"{len(results)} behavior checks baseline-fail -> candidate-pass",
                "details": {"checks": results}}

    def _check_host_ledger(self, ws: Path, contract: Mapping[str, Any]) -> dict[str, Any]:
        ledger = contract.get("ledger") if isinstance(contract.get("ledger"), Mapping) else {}
        if not ledger:
            return {"status": "missing", "reason": "ledger chain/anchor reference missing",
                    "details": {}}
        path = _resolve(ws, ledger.get("path"))
        anchor = _resolve(ws, ledger.get("anchor_path"))
        result = verify_ledger_chain(path, anchor,
                                     expected_head=str(ledger.get("head_hash") or ""),
                                     expected_seq=ledger.get("seq"))
        if result["ok"]:
            return {"status": "pass",
                    "reason": f"ledger chain {result['events']} entries matched external anchor",
                    "details": {"path": str(path), "anchor_path": str(anchor),
                                "events": result["events"], "last_hash": result["last_hash"]}}
        status = "missing" if result.get("missing") else "fail"
        return {"status": status, "reason": "; ".join(result.get("errors") or ["ledger check failed"]),
                "details": {"path": str(path), "anchor_path": str(anchor),
                            "errors": result.get("errors") or []}}

    # ── gate-owned append-only ledger ──────────────────────────────────
    def _gate_ledger_path(self, ws: Path) -> Path:
        return ws / "state" / "evidence_gate" / "ledger.jsonl"

    def _gate_anchor_path(self, ws: Path) -> Path:
        digest = hashlib.sha256(str(ws).encode("utf-8")).hexdigest()[:16]
        return self.anchor_dir / f"evidence-gate-{digest}.jsonl"

    def _write_gate_ledger(self, ws: Path, verdict_id: str, contract_sha: str,
                           subject_id: str, candidate_id: str, mode: str, verdict: str,
                           evidence_refs: list[str], checks: list[dict],
                           reasons: list[str]) -> tuple[dict[str, Any], str]:
        path = self._gate_ledger_path(ws)
        anchor = self._gate_anchor_path(ws)
        chain_ok, anchor_ok = False, False
        entries: list[str] = []
        error = ""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            previous = _last_entry_hash(path)
            base = {
                "schema_version": 1, "recorded_at": _now(), "subject_id": subject_id,
                "candidate_id": candidate_id, "mode": mode, "contract_sha256": contract_sha,
                "verdict": verdict, "evidence_refs": list(evidence_refs),
                "checks_digest": _sha256_json(checks),
            }
            for kind in (EVENT_EVIDENCE_RECORDED, EVENT_PROMOTION_VERDICT):
                entry = dict(base)
                entry["entry_id"] = ("evg_" if kind == EVENT_EVIDENCE_RECORDED else "evv_") + uuid.uuid4().hex[:16]
                entry["kind"] = kind
                entry["summary"] = ("; ".join(reasons)[:500] if reasons else "all deterministic checks passed")
                entry["previous_hash"] = previous
                body = {key: value for key, value in entry.items() if key != "entry_hash"}
                entry["entry_hash"] = _sha256_text(previous + _canonical(body))
                previous = entry["entry_hash"]
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                entries.append(entry["entry_id"])
            chain_ok, _ = _verify_gate_chain(path)
            anchor_ok, error = _write_gate_anchor(anchor, entries, previous)
            if not anchor_ok:
                error = "gate ledger anchor write failed: " + error
        except Exception as exc:  # noqa: BLE001 - surfaced in verdict/check
            error = f"gate ledger write failed: {type(exc).__name__}: {exc}"
        details = {"path": str(path), "entries": entries, "chain_ok": chain_ok,
                   "anchor_ok": anchor_ok, "anchor_path": str(anchor)}
        if error:
            details["error"] = error
        return details, ("" if chain_ok and anchor_ok else (error or "gate ledger verification failed"))

    # ── event emission ─────────────────────────────────────────────────
    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        event = {"name": name, "payload": payload, "emitted_at": _now()}
        self.emitted.append(event)
        emit = getattr(self.ctx, "emit", None) if self.ctx is not None else None
        if callable(emit):
            try:
                emit(name, payload)
            except Exception:  # noqa: BLE001 - event emission must not break verdict
                pass


# ── shared deterministic verification helpers ───────────────────────────
def _last_entry_hash(path: Path) -> str:
    if not path.is_file():
        return ""
    last = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            last = line
    try:
        return str(json.loads(last).get("entry_hash") or "")
    except ValueError:
        return ""


def _verify_gate_chain(path: Path) -> tuple[bool, list[str]]:
    errors: list[str] = []
    prev = ""
    expected_seq = 1
    records = 0
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            records += 1
            if str(record.get("previous_hash") or "") != prev:
                errors.append(f"previous_hash mismatch at entry {records}")
            body = {key: value for key, value in record.items() if key != "entry_hash"}
            expected = _sha256_text(prev + _canonical(body))
            if str(record.get("entry_hash") or "") != expected:
                errors.append(f"entry_hash mismatch at entry {records}")
            prev = str(record.get("entry_hash") or "")
            expected_seq += 1
    except (OSError, ValueError) as exc:
        errors.append(f"gate ledger unreadable: {exc}")
    return (not errors, errors)


def _write_gate_anchor(path: Path, entries: list[str], head: str) -> tuple[bool, str]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"schema_version": 1, "entries": list(entries), "entry_hash": head,
               "anchored_at": _now()}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True, ""
    except Exception as exc:  # noqa: BLE001 - explicit degradation in verdict
        return False, f"{type(exc).__name__}: {exc}"


def verify_ledger_chain(path: Path, anchor_path: Path, *, expected_head: str = "",
                        expected_seq: Any = None) -> dict[str, Any]:
    """Verify a host-format ledger hash chain and its external anchor.

    Supports the evolution ledger record shape (``prev_hash``/``event_hash``)
    and the gate ledger shape (``previous_hash``/``entry_hash``).  The newest
    anchor record must match the chain head; an external anchor is mandatory.
    """

    errors: list[str] = []
    missing = False
    records: list[dict[str, Any]] = []
    if not path.is_file():
        return {"ok": False, "errors": ["ledger file missing"], "missing": True,
                "events": 0, "last_hash": "", "anchor_ok": False}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"ok": False, "errors": [f"ledger unreadable: {exc}"], "missing": True,
                "events": 0, "last_hash": "", "anchor_ok": False}
    prev = ""
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            errors.append(f"unreadable ledger line {index}")
            continue
        if not isinstance(row, dict):
            errors.append(f"non-object ledger line {index}")
            continue
        records.append(row)
        stored = str(row.get("event_hash") or row.get("entry_hash") or "")
        linked = str(row.get("prev_hash") or row.get("previous_hash") or "")
        body = {key: value for key, value in row.items()
                if key not in {"event_hash", "entry_hash"}}
        if "event_hash" in row:
            # Host evolution ledger uses default JSON separators (``", "`` / ``": "``).
            serialized = json.dumps(body, ensure_ascii=False, sort_keys=True)
        else:
            serialized = _canonical(body)
        expected = _sha256_text(prev + serialized)
        if linked != prev:
            errors.append(f"prev hash mismatch at record {len(records)}")
        if stored != expected:
            errors.append(f"record hash mismatch at record {len(records)}")
        prev = stored
    last_hash = str(records[-1].get("event_hash") or records[-1].get("entry_hash") or "") if records else ""
    if expected_head and expected_head != last_hash:
        errors.append("declared ledger head does not match chain tail")
    if expected_seq is not None and int(expected_seq or 0) != len(records):
        errors.append("declared ledger seq does not match record count")
    anchors: list[dict[str, Any]] = []
    if not anchor_path.is_file():
        missing = True
        errors.append("external anchor missing")
    else:
        try:
            for line in anchor_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    row = json.loads(line)
                    if isinstance(row, dict):
                        anchors.append(row)
        except (OSError, ValueError) as exc:
            errors.append(f"anchor unreadable: {exc}")
    anchor_ok = False
    if anchors:
        latest = anchors[-1]
        head = str(latest.get("event_hash") or latest.get("entry_hash") or "")
        anchor_ok = bool(head and head == last_hash)
        if not anchor_ok:
            errors.append("ledger head does not match external anchor")
    elif not missing:
        missing = True
        errors.append("external anchor is empty")
    return {"ok": bool(not errors and anchor_ok), "errors": errors, "missing": missing,
            "events": len(records), "last_hash": last_hash, "anchor_ok": anchor_ok}


def build(ctx: Any = None) -> EvidenceGateComponent:
    return EvidenceGateComponent(ctx)
