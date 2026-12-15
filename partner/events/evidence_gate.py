"""Host adapter for the independent ``evidence_gate`` component.

Boundary
--------
* ``partner.components.evidence_gate`` is intentionally host-free (stdlib +
  local files only).
* This adapter is the only glue that knows host event locations and how to
  translate a real replay/event into an evidence contract.  It does not reach
  into private host implementations: it reads the public Event Fabric /
  evolution journal files, and the replay records that already exist under
  ``state/evolution/replays``.
* It emits component protocol events ``evidence.recorded`` and
  ``promotion.verdict`` into ``state/evidence_gate/events.jsonl`` (and an
  optional caller callback).  The component's own verdict ledger is appended
  to ``state/evidence_gate/ledger.jsonl`` with an external anchor.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping

from partner.components.evidence_gate.component import (
    EVENT_EVIDENCE_RECORDED,
    EVENT_PROMOTION_VERDICT,
    EvidenceGateComponent,
)

SUPPORTED_EVENT_NAMES = (
    "evolution.replay",
    "replay.recorded",
    "promotion.requested",
    "self_evolution.promotion_decide",
    "evidence.requested",
    "experiment/completed",
    "policy/promoted",
    "policy/inconclusive",
    "policy/rejected",
)


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def contract_from_replay(replay_path: str | Path) -> dict[str, Any]:
    """Translate a recorded real replay into an evidence_gate contract."""

    path = Path(replay_path).expanduser().resolve()
    replay = json.loads(path.read_text(encoding="utf-8"))
    out_dir = path.parent
    replay_id = str(replay.get("replay_id") or path.stem)
    metrics = replay.get("metrics") if isinstance(replay.get("metrics"), dict) else {}
    baseline = metrics.get("baseline") if isinstance(metrics.get("baseline"), dict) else {}
    candidate = metrics.get("candidate") if isinstance(metrics.get("candidate"), dict) else {}
    review = replay.get("review") if isinstance(replay.get("review"), dict) else {}
    generator_hint = (
        review.get("auxiliary_source")
        or (replay.get("review") or {}).get("auxiliary_source")
        or {"kind": "model", "provider": "unknown", "model": "unknown"}
    )
    if not isinstance(generator_hint, Mapping):
        generator_hint = {"kind": "model", "provider": "unknown", "model": "unknown"}
    generator_source = {
        "kind": str(generator_hint.get("kind") or "model"),
        "provider": str(generator_hint.get("provider") or "unknown"),
        "model": str(generator_hint.get("model") or "unknown"),
    }
    fingerprint = _sha(generator_source)[:24]
    frozen_task = _sha({
        "acceptance_test": replay.get("acceptance_test"),
        "held_out_test": replay.get("held_out_test"),
        "baseline_revision": replay.get("baseline_revision"),
        "candidate_revision": replay.get("candidate_revision"),
    })[:24]
    budget = _sha({"replay_id": replay_id, "frozen_task": frozen_task})[:24]
    verify = ((replay.get("ledger") or {}).get("verify") or {}) if isinstance(replay.get("ledger"), dict) else {}
    ledger_path = out_dir / "ledger_workspace" / "share" / "mind" / "governance" / "evolution_events.jsonl"
    anchor_path = str(verify.get("anchor_path") or "")
    evidence: list[dict[str, str]] = []
    candidates = [path, out_dir / "outcome_metrics.json"]
    for arm in ("baseline", "candidate"):
        for kind in ("acceptance", "heldout"):
            candidates.append(out_dir / f"{arm}-{kind}.json")
    for item in candidates:
        if item.is_file() and item != path:
            evidence.append({"path": str(item), "sha256": _sha_file(item), "role": item.name})
    evidence.append({"path": str(path), "sha256": _sha_file(path), "role": "replay"})
    outcome = dict(replay.get("outcome_contract") or {})
    feature = replay.get("feature_acceptance") if isinstance(replay.get("feature_acceptance"), dict) else {}
    checks = []
    for row in feature.get("checks") or []:
        if isinstance(row, Mapping) and row.get("test_name"):
            checks.append({
                "test_name": str(row.get("test_name")),
                "baseline_failed": bool(row.get("baseline_failed")),
                "candidate_passed": bool(row.get("candidate_passed")),
            })
    contract: dict[str, Any] = {
        "schema_version": 1,
        "contract_id": "replay-" + replay_id,
        "subject": {
            "subject_id": "replay:" + replay_id,
            "candidate_id": str(replay.get("candidate_revision") or replay_id),
            "project_id": "agent_self_evolution",
        },
        "generator": {**generator_source, "fingerprint": fingerprint},
        "baseline": {
            "executed": True,
            "task_digest": frozen_task,
            "budget_fingerprint": budget,
            "model_fingerprint": fingerprint,
            "metrics": dict(baseline),
        },
        "candidate": {
            "executed": True,
            "task_digest": frozen_task,
            "budget_fingerprint": budget,
            "model_fingerprint": fingerprint,
            "metrics": dict(candidate),
        },
        "held_out": {
            "tests": [str(replay.get("held_out_test") or "held-out")],
            "baseline": {"total": int(baseline.get("held_out_total") or 0),
                         "passed": int(baseline.get("held_out_passed") or 0)},
            "candidate": {"total": int(candidate.get("held_out_total") or 0),
                          "passed": int(candidate.get("held_out_passed") or 0)},
        },
        "outcome_contract": outcome,
        "review": {
            "reviewer_source": dict(replay.get("reviewer_source") or review.get("reviewer_source") or {}),
            "accepted": bool((replay.get("review_gate") or {}).get("ok", review.get("accepted", False))),
            "problems": list(review.get("problems") or []),
            "auxiliary_source": dict(generator_source),
        },
        "evidence": evidence,
        "ledger": {
            "path": str(ledger_path),
            "anchor_path": anchor_path,
            "head_hash": str(verify.get("last_hash") or ""),
            "seq": int(verify.get("events") or 0),
        },
        "feature_acceptance": {"checks": checks} if checks else {},
        "llm_notes": ["replay evidence; deterministic checks decide; LLM notes are not used"],
        "notes": "Replay contract derived from recorded baseline/candidate runs; budget/task digests bind the frozen replay task closure.",
    }
    if not contract["feature_acceptance"]:
        contract.pop("feature_acceptance")
    return contract


DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "mode": "record_only",
    "interval_seconds": 5.0,
    "anchor_dir": "",
    "experiment_lookback_hours": 48.0,
}


def load_settings(workspace: str | Path) -> dict[str, Any]:
    """Main-ledger settings: config file, then env overrides.

    Defaults: enabled (record_only) so the production ledger exists; set
    ``enabled=false`` in ``<workspace>/config/evidence_gate.json`` to disable,
    and set ``mode=enforce`` to let the gate block non-promoted decisions.
    """

    path = Path(workspace).expanduser().resolve() / "config" / "evidence_gate.json"
    value = dict(DEFAULT_SETTINGS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict):
        for key, default in DEFAULT_SETTINGS.items():
            if key in raw:
                value[key] = raw[key]
    env_mode = str(os.environ.get("PARTNER_EVIDENCE_GATE_MODE") or "").strip()
    if env_mode:
        value["mode"] = env_mode
    env_enabled = str(os.environ.get("PARTNER_EVIDENCE_GATE_ENABLED") or "").strip().lower()
    if env_enabled in {"0", "false", "no", "off"}:
        value["enabled"] = False
    elif env_enabled in {"1", "true", "yes", "on"}:
        value["enabled"] = True
    value["enabled"] = bool(value.get("enabled"))
    value["mode"] = str(value.get("mode") or "record_only").strip()
    if value["mode"] not in {"record_only", "enforce"}:
        value["mode"] = "record_only"
    try:
        value["interval_seconds"] = max(0.2, float(value.get("interval_seconds") or 5.0))
    except (TypeError, ValueError):
        value["interval_seconds"] = 5.0
    try:
        value["experiment_lookback_hours"] = max(0.0, float(value.get("experiment_lookback_hours") or 48.0))
    except (TypeError, ValueError):
        value["experiment_lookback_hours"] = 48.0
    value["anchor_dir"] = str(value.get("anchor_dir") or "")
    return value


def _event_age_ok(row: Mapping[str, Any], lookback_hours: float) -> bool:
    if lookback_hours <= 0:
        return True
    raw = str(row.get("occurred_at") or row.get("created_at") or "").strip()
    if not raw:
        return True
    try:
        from datetime import datetime, timezone
        text = raw.replace("Z", "+00:00")
        when = datetime.fromisoformat(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - when.astimezone(timezone.utc)).total_seconds()
        return age <= lookback_hours * 3600
    except (TypeError, ValueError):
        return True


def contract_from_experiment(workspace: str | Path, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build an evidence contract from a real governance experiment completion.

    Only real experiment/decision files are read; missing arms/outcome/review/
    ledger stay missing so the gate returns inconclusive instead of inventing
    evidence.  No notes/memory/old projects are involved.
    """

    root = Path(workspace).expanduser().resolve()
    experiment_id = str(payload.get("experiment_id") or "").strip()
    if not experiment_id:
        return None
    exp_path = root / "share" / "mind" / "governance" / "experiments" / f"{experiment_id}.json"
    try:
        experiment = json.loads(exp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        experiment = {}
    if not isinstance(experiment, dict):
        experiment = {}
    decision_path = root / "share" / "mind" / "governance" / "promotion_decisions.jsonl"
    decisions: list[dict[str, Any]] = []
    try:
        for line in decision_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and str(row.get("experiment_id") or "") == experiment_id:
                decisions.append(row)
    except OSError:
        pass
    latest = decisions[-1] if decisions else {}
    decision = str(payload.get("decision") or latest.get("decision") or "inconclusive")
    candidate_id = str(payload.get("candidate_id") or latest.get("candidate_id") or f"experiment:{experiment_id}")
    project_id = str(experiment.get("project_id") or "")
    criteria = experiment.get("success_criteria") or []
    baseline_metrics = dict(latest.get("metrics_before") or payload.get("baseline_metrics") or {})
    candidate_metrics = dict(latest.get("metrics_after") or payload.get("candidate_metrics") or {})
    task_material = {"experiment_id": experiment_id, "hypothesis": experiment.get("hypothesis") or "",
                     "intervention": experiment.get("intervention") or "",
                     "success_criteria": criteria, "tests": experiment.get("tests") or []}
    task_digest = _sha(task_material)[:24]
    budget_digest = _sha({"experiment_id": experiment_id, "budget": "governance-experiment"})[:24]
    model_fp = "unknown-model"
    generator = {"kind": "rules", "provider": "governance",
                 "model": "experiment-ledger", "fingerprint": _sha({"experiment_id": experiment_id})[:24]}
    evidence: list[dict[str, str]] = []
    if exp_path.is_file():
        evidence.append({"path": str(exp_path), "sha256": _sha_file(exp_path), "role": "governance-experiment"})
    if decision_path.is_file() and latest:
        evidence.append({"path": str(decision_path), "sha256": _sha_file(decision_path),
                         "role": "promotion-decisions"})
    evidence_refs = list(payload.get("evidence") or payload.get("evidence_refs") or [])
    for raw in evidence_refs:
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = root / path
        if path.is_file():
            evidence.append({"path": str(path), "sha256": _sha_file(path), "role": "event-evidence"})
    reviewed = bool(latest.get("review") or payload.get("review"))
    review = latest.get("review") if isinstance(latest.get("review"), dict) else (
        payload.get("review") if isinstance(payload.get("review"), dict) else {})
    contract: dict[str, Any] = {
        "schema_version": 1,
        "contract_id": "experiment-" + experiment_id,
        "subject": {"subject_id": "experiment:" + experiment_id,
                    "candidate_id": candidate_id, "project_id": project_id},
        "generator": generator,
        "baseline": {"executed": bool(baseline_metrics), "task_digest": task_digest,
                     "budget_fingerprint": budget_digest, "model_fingerprint": model_fp,
                     "metrics": baseline_metrics},
        "candidate": {"executed": bool(candidate_metrics), "task_digest": task_digest,
                      "budget_fingerprint": budget_digest, "model_fingerprint": model_fp,
                      "metrics": candidate_metrics},
        "held_out": dict(payload.get("held_out") or {
            "tests": [], "baseline": {"total": 0, "passed": 0},
            "candidate": {"total": 0, "passed": 0}}),
        "outcome_contract": dict(payload.get("outcome_contract") or {}),
        "review": review if reviewed else {},
        "evidence": evidence,
        "ledger": {},
        "notes": ("Derived from real governance experiment/decision events; "
                  f"existing_promotion={decision}; missing fields remain missing for the gate."),
    }
    counterfactual = payload.get("counterfactual")
    if isinstance(counterfactual, Mapping) and counterfactual.get("contract_id") and counterfactual.get("verdict"):
        contract["counterfactual"] = {
            "contract_id": str(counterfactual.get("contract_id")),
            "verdict": str(counterfactual.get("verdict")),
            "arm_refs": [str(item) for item in (counterfactual.get("arm_refs") or []) if str(item)],
            **({"effect": dict(counterfactual["effect"])} if isinstance(counterfactual.get("effect"), Mapping) else {}),
            **({"dirty_arm": bool(counterfactual["dirty_arm"])} if "dirty_arm" in counterfactual else {}),
        }
    return contract


class EvidenceGateAdapter:
    """Read real host events/replays and drive the independent component."""

    def __init__(self, workspace: str | Path, *, mode: str | None = None,
                 anchor_dir: str | Path | None = None,
                 emit: Callable[[str, dict], None] | None = None,
                 settings: Mapping[str, Any] | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        loaded = dict(load_settings(self.workspace))
        if settings:
            loaded.update(dict(settings))
        self.mode = mode or str(loaded.get("mode") or "record_only")
        self.enabled = bool(loaded.get("enabled", True))
        self.interval_seconds = float(loaded.get("interval_seconds") or 5.0)
        self.experiment_lookback_hours = float(loaded.get("experiment_lookback_hours") or 48.0)
        chosen_anchor = str(anchor_dir or loaded.get("anchor_dir") or "").strip()
        settings_for_component: dict[str, Any] = {"mode": self.mode}
        if chosen_anchor:
            settings_for_component["anchor_dir"] = chosen_anchor
        self._ctx = SimpleNamespace(workspace=str(self.workspace), settings=settings_for_component, emit=None)
        self.component = EvidenceGateComponent(self._ctx)
        self.emit_callback = emit
        self.state_dir = self.workspace / "state" / "evidence_gate"

    # ── event emission ─────────────────────────────────────────────────
    def _persist_emitted(self) -> list[dict[str, Any]]:
        events = self.component.drain_events()
        if not events:
            return []
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / "events.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
                if callable(self.emit_callback):
                    try:
                        self.emit_callback(str(event.get("name") or ""), dict(event.get("payload") or {}))
                    except Exception:  # noqa: BLE001 - emission callback is best effort
                        pass
        return events

    # ── event protocol ─────────────────────────────────────────────────
    def handle_event(self, event: Mapping[str, Any]) -> dict[str, Any] | None:
        """Evaluate one normalized real event carrying a contract or replay."""

        if not isinstance(event, Mapping):
            return None
        event_name = str(event.get("event_name") or event.get("event_type") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else event
        if event_name == "experiment/completed" and isinstance(payload, Mapping):
            contract = contract_from_experiment(self.workspace, payload)
            if isinstance(contract, Mapping) and contract:
                existing = str(payload.get("decision") or "")
                verdict = self.component.evaluate(contract, mode=self.mode,
                                                  existing_promotion=existing)
                self._persist_emitted()
                return verdict
            return None
        contract = payload.get("contract") if isinstance(payload, Mapping) else None
        if not isinstance(contract, Mapping):
            replay_path = payload.get("replay_path") if isinstance(payload, Mapping) else None
            if not replay_path and event.get("event_name") in {"evolution.replay", "replay.recorded"}:
                replay_path = payload.get("path") if isinstance(payload, Mapping) else None
            if replay_path:
                try:
                    contract = contract_from_replay(replay_path)
                except (OSError, ValueError):
                    contract = None
        if not isinstance(contract, Mapping) or not contract:
            return None
        existing = str(payload.get("existing_promotion") or event.get("existing_promotion") or "")
        mode = str(event.get("mode") or self.mode)
        verdict = self.component.evaluate(contract, mode=mode, existing_promotion=existing)
        self._persist_emitted()
        return verdict

    def on_event(self, event: Mapping[str, Any]) -> dict[str, Any] | None:
        return self.handle_event(event)

    # ── real event subscription (file-backed, cursor) ──────────────────
    def _cursor_path(self) -> Path:
        return self.state_dir / "cursor.json"

    def _read_cursor(self) -> dict[str, Any]:
        try:
            value = json.loads(self._cursor_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            value = {}
        return value if isinstance(value, dict) else {}

    def _write_cursor(self, cursor: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._cursor_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cursor, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._cursor_path())

    def _event_files(self) -> list[Path]:
        return [
            self.workspace / "state" / "event_fabric" / "events.jsonl",
            self.workspace / "share" / "mind" / "governance" / "evolution_events.jsonl",
            self.workspace / "share" / "mind" / "governance" / "evolution_events_epoch2.jsonl",
        ]

    def _replay_files(self) -> list[Path]:
        root = self.workspace / "state" / "evolution" / "replays"
        if not root.is_dir():
            return []
        candidates = set(root.glob("*.json")) | set(root.glob("*/replay.json"))
        actual: list[Path] = []
        for path in sorted(candidates):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            # Panel summary files (state/evolution/replays/<id>.json) are not
            # complete replay records; only evaluate files with arms + ledger.
            if isinstance(value, dict) and isinstance(value.get("arms"), dict) and value.get("ledger"):
                actual.append(path)
        return actual

    def poll_once(self, *, include_existing: bool = True) -> list[dict[str, Any]]:
        """Read new real events/replays since the cursor and evaluate those with contracts."""

        cursor = self._read_cursor()
        lines = dict(cursor.get("lines") or {})
        seen_replays = list(cursor.get("replays") or [])
        verdicts: list[dict[str, Any]] = []
        for path in self._event_files():
            if not path.is_file():
                continue
            key = str(path)
            try:
                raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            start = int(lines.get(key) or 0)
            if start > len(raw_lines):
                start = 0
            for line in raw_lines[start:]:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                name = str(row.get("event_type") or row.get("event_name") or row.get("name") or "")
                if name not in SUPPORTED_EVENT_NAMES:
                    continue
                if name in {"experiment/completed", "policy/promoted",
                            "policy/inconclusive", "policy/rejected"}:
                    if not _event_age_ok(row, self.experiment_lookback_hours):
                        continue
                    if name != "experiment/completed":
                        continue
                payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
                verdict = self.handle_event({"event_name": name, "payload": payload,
                                             "event": row})
                if verdict is not None:
                    verdicts.append(verdict)
            lines[key] = len(raw_lines)
        for replay_path in self._replay_files():
            try:
                replay = json.loads(replay_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            replay_id = str(replay.get("replay_id") or replay_path.stem)
            if replay_id in seen_replays:
                continue
            verdict = self.handle_event({"event_name": "evolution.replay",
                                         "payload": {"replay_path": str(replay_path),
                                                     "existing_promotion": str(replay.get("decision") or "")}})
            if verdict is not None:
                verdicts.append(verdict)
            seen_replays.append(replay_id)
        self._write_cursor({"lines": lines, "replays": seen_replays})
        return verdicts


def apply_to_promotion(promotion_result: Mapping[str, Any] | None, contract: Mapping[str, Any],
                       *, workspace: str | Path, mode: str = "record_only",
                       anchor_dir: str | Path | None = None,
                       existing_promotion: str = "") -> dict[str, Any]:
    """Compare/guard an existing promotion result with the evidence gate.

    ``record_only`` always leaves ``promotion_result`` unchanged and records
    divergence.  ``enforce`` replaces a non-promoted gate result with a blocked
    decision (no production effect).  Gate ledger writes happen in the supplied
    isolated workspace, never in an unrelated production ledger.
    """

    adapter = EvidenceGateAdapter(workspace, mode=mode, anchor_dir=anchor_dir)
    existing = existing_promotion or str((promotion_result or {}).get("status")
                                         or (promotion_result or {}).get("decision") or "")
    verdict = adapter.component.evaluate(contract, mode=mode, existing_promotion=existing)
    adapter._persist_emitted()
    output: dict[str, Any] = {
        "mode": mode,
        "existing_promotion": existing,
        "verdict": verdict,
        "divergence": verdict.get("divergence"),
        "blocked": bool(verdict.get("blocked")),
    }
    if mode == "enforce" and not verdict.get("promotion_allowed"):
        original = dict(promotion_result or {})
        original["status"] = ("rejected" if verdict.get("verdict") == "rejected" else "inconclusive")
        original["evidence_gate_blocked"] = True
        original["evidence_gate_verdict"] = verdict.get("verdict")
        original["evidence_gate_reasons"] = list(verdict.get("reasons") or [])
        original["production_effective"] = False
        output["promotion"] = original
    else:
        output["promotion"] = dict(promotion_result or {})
    return output


def build_adapter(workspace: str | Path, *, mode: str | None = None,
                  anchor_dir: str | Path | None = None,
                  emit: Callable[[str, dict], None] | None = None) -> EvidenceGateAdapter:
    return EvidenceGateAdapter(workspace, mode=mode, anchor_dir=anchor_dir, emit=emit)


class _AdapterFactory:
    """Registered in the composition root; constructs an adapter on demand."""

    def __call__(self, workspace: str | Path, **kwargs: Any) -> EvidenceGateAdapter:
        return build_adapter(workspace, **kwargs)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return "<EvidenceGateAdapterFactory>"


ADAPTER_FACTORY = _AdapterFactory()

# Optional env-gated startup subscription.  The composition root calls
# ``maybe_start_subscription``; when the env flag is absent nothing runs.
_SUBSCRIPTION: dict[str, Any] = {"thread": None, "stop": None, "workspace": ""}


def start_subscription(workspace: str | Path, *, interval: float = 5.0,
                       mode: str | None = None, anchor_dir: str | Path | None = None) -> EvidenceGateAdapter:
    """Start a daemon poller over real event/replay files (idempotent)."""

    import threading
    import time

    adapter = build_adapter(workspace, mode=mode, anchor_dir=anchor_dir)
    existing = _SUBSCRIPTION.get("thread")
    if existing is not None and getattr(existing, "is_alive", lambda: False)():
        return adapter
    stop = threading.Event()

    def _loop() -> None:
        while not stop.is_set():
            try:
                adapter.poll_once()
            except Exception:  # noqa: BLE001 - subscription must not crash host
                pass
            stop.wait(max(0.2, float(interval)))

    thread = threading.Thread(target=_loop, name="evidence-gate-subscribe", daemon=True)
    _SUBSCRIPTION.update({"thread": thread, "stop": stop, "workspace": str(workspace)})
    thread.start()
    return adapter


def stop_subscription() -> None:
    stop = _SUBSCRIPTION.get("stop")
    if stop is not None:
        stop.set()
    _SUBSCRIPTION.update({"thread": None, "stop": None, "workspace": ""})


def maybe_start_main(workspace: str | Path | None = None) -> EvidenceGateAdapter | None:
    """Start the production main-ledger poller according to workspace config.

    Defaults to enabled + record_only; ``config/evidence_gate.json`` can set
    ``enabled=false`` or ``mode=enforce``.  The legacy env-only helper below is
    retained for explicit tests/opt-in callers.
    """

    ws = workspace or os.environ.get("PARTNER_WORKSPACE") or (Path.home() / "partner_workspace")
    settings = load_settings(ws)
    if not settings.get("enabled"):
        return None
    return start_subscription(
        ws, interval=float(settings.get("interval_seconds") or 5.0),
        mode=str(settings.get("mode") or "record_only"),
        anchor_dir=str(settings.get("anchor_dir") or "") or None,
    )


def maybe_start_from_env(workspace: str | Path | None = None) -> EvidenceGateAdapter | None:
    if str(os.environ.get("PARTNER_EVIDENCE_GATE_SUBSCRIBE") or "").lower() not in {"1", "true", "yes"}:
        return None
    ws = workspace or os.environ.get("PARTNER_WORKSPACE") or os.getcwd()
    return start_subscription(ws)


__all__ = [
    "ADAPTER_FACTORY",
    "EvidenceGateAdapter",
    "SUPPORTED_EVENT_NAMES",
    "apply_to_promotion",
    "build_adapter",
    "contract_from_experiment",
    "contract_from_replay",
    "load_settings",
    "maybe_start_main",
    "maybe_start_from_env",
    "start_subscription",
    "stop_subscription",
]
